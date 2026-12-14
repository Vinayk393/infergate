import json
import os
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from infergate_worker.config import get_settings
from infergate_worker.db import get_conn, get_job
from infergate_worker.jobs_api import app
from infergate_worker.sqs_client import SqsHelper
from infergate_worker.worker import process_sqs_message, replay_dlq

UPSTREAM_URL = os.getenv("UPSTREAM_URL", "http://upstream-mock:8001").rstrip("/")


@pytest.fixture(autouse=True)
def clean_db_and_queues():
    settings = get_settings()
    with get_conn(settings.database_url) as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE jobs;")
            conn.commit()
    sqs = SqsHelper(settings)
    q_url, dlq_url = sqs.ensure_queues()
    for url in (q_url, dlq_url):
        while True:
            resp = sqs.client.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
            msgs = resp.get("Messages", [])
            if not msgs:
                break
            for m in msgs:
                sqs.client.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
    # Reset upstream faults
    httpx.post(f"{UPSTREAM_URL}/admin/faults", json={"error_rate": 0.0, "timeout_rate": 0.0, "latency_ms": 5})
    yield
    httpx.post(f"{UPSTREAM_URL}/admin/faults", json={"error_rate": 0.0, "timeout_rate": 0.0, "latency_ms": 15})


def test_idempotency_conflict_and_pagination():
    client = TestClient(app)
    headers = {"X-Tenant-Id": "t-int", "Idempotency-Key": f"idem-{uuid.uuid4()}"}
    payload = {"prompt": "hello async", "model": "mock-llm-7b", "max_tokens": 32}

    r1 = client.post("/v1/jobs", json=payload, headers=headers)
    assert r1.status_code == 202
    job_id = r1.json()["job"]["id"]
    assert r1.json()["idempotent_replay"] is False

    # Same key + same payload -> idempotent replay (200)
    r2 = client.post("/v1/jobs", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["job"]["id"] == job_id
    assert r2.json()["idempotent_replay"] is True

    # Same key + different payload -> 409 Conflict
    r3 = client.post("/v1/jobs", json={"prompt": "different", "model": "mock-llm-7b"}, headers=headers)
    assert r3.status_code == 409

    # Create 2 more jobs and test cursor pagination
    for i in range(2):
        r = client.post(
            "/v1/jobs",
            json={"prompt": f"page-{i}"},
            headers={"X-Tenant-Id": "t-int", "Idempotency-Key": f"idem-p-{i}-{uuid.uuid4()}"},
        )
        assert r.status_code == 202

    p1 = client.get("/v1/jobs?limit=2", headers={"X-Tenant-Id": "t-int"})
    assert p1.status_code == 200
    d1 = p1.json()
    assert len(d1["items"]) == 2
    assert d1["next_cursor"] is not None

    p2 = client.get(f"/v1/jobs?limit=2&cursor={d1['next_cursor']}", headers={"X-Tenant-Id": "t-int"})
    assert p2.status_code == 200
    assert len(p2.json()["items"]) == 1
    assert p2.json()["next_cursor"] is None


def test_duplicate_sqs_delivery_safety():
    client = TestClient(app)
    settings = get_settings()
    sqs = SqsHelper(settings)

    r = client.post(
        "/v1/jobs",
        json={"prompt": "dedup test"},
        headers={"X-Tenant-Id": "t-dedup", "Idempotency-Key": f"dedup-{uuid.uuid4()}"},
    )
    assert r.status_code == 202
    job = r.json()["job"]

    msgs = sqs.receive_messages(max_messages=1, wait_time_sec=2)
    assert len(msgs) == 1

    with httpx.Client(timeout=2.0) as http_cli:
        outcome1 = process_sqs_message(msgs[0], settings, sqs, http_cli)
        assert outcome1 == "completed"

        # Simulate duplicate SQS delivery of the exact same job payload
        sqs.send_job(body=json.loads(msgs[0]["Body"]))
        dup_msgs = sqs.receive_messages(max_messages=1, wait_time_sec=2)
        assert len(dup_msgs) == 1
        outcome2 = process_sqs_message(dup_msgs[0], settings, sqs, http_cli)
        assert outcome2 == "skipped_completed"

    with get_conn(settings.database_url) as conn:
        final_job = get_job(conn, job["id"])
        assert final_job["status"] == "completed"
        assert final_job["attempt_count"] == 1


def test_retry_backoff_dlq_and_replay():
    client = TestClient(app)
    settings = get_settings()
    sqs = SqsHelper(settings)

    # Inject 100% 500 errors on upstream-mock
    httpx.post(f"{UPSTREAM_URL}/admin/faults", json={"error_rate": 1.0, "latency_ms": 1})

    r = client.post(
        "/v1/jobs",
        json={"prompt": "will fail to dlq"},
        headers={"X-Tenant-Id": "t-dlq", "Idempotency-Key": f"dlq-{uuid.uuid4()}"},
    )
    assert r.status_code == 202
    job_id = r.json()["job"]["id"]

    msgs = sqs.receive_messages(max_messages=1, wait_time_sec=2)
    assert len(msgs) == 1

    with httpx.Client(timeout=2.0) as http_cli:
        outcome = process_sqs_message(msgs[0], settings, sqs, http_cli)
        assert outcome == "dead_lettered"

    with get_conn(settings.database_url) as conn:
        j = get_job(conn, job_id)
        assert j["status"] == "dead_lettered"
        assert j["attempt_count"] == settings.max_attempts

    # Heal upstream and replay DLQ
    httpx.post(f"{UPSTREAM_URL}/admin/faults", json={"error_rate": 0.0, "latency_ms": 5})
    replayed = replay_dlq(settings=settings, max_messages=10)
    assert replayed == 1

    re_msgs = sqs.receive_messages(max_messages=1, wait_time_sec=2)
    assert len(re_msgs) == 1
    with httpx.Client(timeout=2.0) as http_cli:
        outcome2 = process_sqs_message(re_msgs[0], settings, sqs, http_cli)
        assert outcome2 == "completed"

    with get_conn(settings.database_url) as conn:
        j2 = get_job(conn, job_id)
        assert j2["status"] == "completed"
