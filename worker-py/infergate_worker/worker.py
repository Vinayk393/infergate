import json
import random
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

import httpx

from infergate_worker.config import Settings, get_settings
from infergate_worker.db import (
    claim_job_for_execution,
    get_conn,
    get_job,
    mark_job_completed,
    mark_job_dead_lettered,
    mark_job_retry_pending,
    reset_job_for_replay,
)
from infergate_worker.logging_utils import log_json
from infergate_worker.otel_export import emit_span, now_ns
from infergate_worker.sqs_client import SqsHelper

_RUNNING = True


def _handle_signal(signum, _frame):
    global _RUNNING
    _RUNNING = False


def compute_full_jitter_backoff(base_sec: float, attempt: int) -> float:
    cap = base_sec * (2 ** max(0, attempt - 1))
    return random.uniform(0.0, cap)


def process_sqs_message(
    msg: Dict[str, Any],
    settings: Settings,
    sqs: SqsHelper,
    http_client: httpx.Client,
) -> str:
    """Processes one SQS message. Returns outcome string for testing/observability."""
    receipt = msg["ReceiptHandle"]
    body = json.loads(msg["Body"])
    job_id = body["job_id"]
    payload = body["payload"]

    attrs = msg.get("MessageAttributes", {})
    traceparent = (
        attrs.get("traceparent", {}).get("StringValue")
        or body.get("traceparent")
        or ""
    )
    trace_id = body.get("trace_id", "")

    with get_conn(settings.database_url) as conn:
        claimed = claim_job_for_execution(
            conn, job_id=job_id, stale_running_sec=settings.stale_running_sec
        )
        if claimed is None:
            existing = get_job(conn, job_id=job_id)
            if existing and existing["status"] in ("completed", "dead_lettered"):
                sqs.delete_message(receipt)
                log_json(
                    "INFO",
                    "worker-py",
                    "duplicate_delivery_skipped",
                    trace_id=trace_id,
                    job_id=job_id,
                    status=existing["status"],
                )
                return f"skipped_{existing['status']}"
            log_json(
                "WARN",
                "worker-py",
                "job_currently_running_by_other_worker",
                trace_id=trace_id,
                job_id=job_id,
            )
            return "in_progress_elsewhere"

        attempt = claimed["attempt_count"]
        max_attempts = claimed["max_attempts"]

        while True:
            t0 = time.perf_counter()
            span_start = now_ns()
            last_error: Optional[str] = None
            try:
                headers = {"traceparent": traceparent} if traceparent else {}
                resp = http_client.post(
                    f"{settings.upstream_url}/v1/generate",
                    json=payload,
                    headers=headers,
                )
                latency_ms = (time.perf_counter() - t0) * 1000.0
                emit_span("worker-py", "process_job", traceparent, span_start, now_ns(), resp.status_code)
                if resp.status_code == 200:
                    result = resp.json()
                    mark_job_completed(conn, job_id=job_id, result=result)
                    sqs.delete_message(receipt)
                    log_json(
                        "INFO",
                        "worker-py",
                        "job_completed",
                        trace_id=trace_id,
                        job_id=job_id,
                        attempt=attempt,
                        latency_ms=latency_ms,
                    )
                    return "completed"
                last_error = f"Upstream HTTP {resp.status_code}: {resp.text[:200]}"
            except Exception as exc:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                last_error = f"Upstream error: {exc}"

            log_json(
                "WARN",
                "worker-py",
                "job_attempt_failed",
                trace_id=trace_id,
                job_id=job_id,
                attempt=attempt,
                latency_ms=latency_ms,
                error=last_error,
            )

            if attempt >= max_attempts:
                mark_job_dead_lettered(conn, job_id=job_id, error_message=last_error)
                sqs.send_to_dlq(body=body, traceparent=traceparent, error=last_error)
                sqs.delete_message(receipt)
                log_json(
                    "ERROR",
                    "worker-py",
                    "job_dead_lettered",
                    trace_id=trace_id,
                    job_id=job_id,
                    attempt=attempt,
                    error=last_error,
                )
                return "dead_lettered"

            backoff = compute_full_jitter_backoff(settings.base_backoff_sec, attempt)
            time.sleep(backoff)
            mark_job_retry_pending(conn, job_id=job_id, error_message=last_error)
            reclaimed = claim_job_for_execution(
                conn, job_id=job_id, stale_running_sec=settings.stale_running_sec
            )
            if reclaimed is None:
                return "lost_claim"
            attempt = reclaimed["attempt_count"]


def run_worker_loop(settings: Optional[Settings] = None) -> None:
    cfg = settings or get_settings()
    sqs = SqsHelper(cfg)
    sqs.ensure_queues()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    log_json(
        "INFO",
        "worker-py",
        "worker_started",
        concurrency=cfg.worker_concurrency,
        queue=cfg.sqs_queue_name,
    )

    timeout = httpx.Timeout(cfg.upstream_timeout_ms / 1000.0)
    with httpx.Client(timeout=timeout) as http_client:
        with ThreadPoolExecutor(max_workers=cfg.worker_concurrency) as executor:
            futures = set()
            while _RUNNING:
                done = {f for f in futures if f.done()}
                for f in done:
                    try:
                        f.result()
                    except Exception as exc:
                        log_json("ERROR", "worker-py", "worker_task_exception", error=str(exc))
                futures -= done

                available = cfg.worker_concurrency - len(futures)
                if available <= 0:
                    time.sleep(0.05)
                    continue

                msgs = sqs.receive_messages(max_messages=min(10, available), wait_time_sec=2)
                for msg in msgs:
                    futures.add(executor.submit(process_sqs_message, msg, cfg, sqs, http_client))

            for f in futures:
                f.result()


def replay_dlq(settings: Optional[Settings] = None, max_messages: int = 100) -> int:
    cfg = settings or get_settings()
    sqs = SqsHelper(cfg)
    sqs.ensure_queues()

    replayed = 0
    with get_conn(cfg.database_url) as conn:
        while replayed < max_messages:
            msgs = sqs.receive_dlq_messages(max_messages=min(10, max_messages - replayed))
            if not msgs:
                break
            for msg in msgs:
                body = json.loads(msg["Body"])
                job_id = body["job_id"]
                trace_id = body.get("trace_id", "")
                traceparent = body.get("traceparent", "")
                reset_job_for_replay(conn, job_id=job_id)
                sqs.send_job(body=body, traceparent=traceparent)
                sqs.delete_dlq_message(msg["ReceiptHandle"])
                log_json("INFO", "worker-py", "dlq_message_replayed", trace_id=trace_id, job_id=job_id)
                replayed += 1
    return replayed
