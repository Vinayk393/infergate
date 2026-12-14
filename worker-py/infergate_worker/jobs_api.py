import hashlib
import json
import secrets
from typing import Optional

import psycopg
from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from infergate_worker.config import get_settings
from infergate_worker.db import (
    create_or_get_idempotent_job,
    get_conn,
    get_job,
    list_jobs,
)
from infergate_worker.logging_utils import log_json
from infergate_worker.sqs_client import SqsHelper

settings = get_settings()
sqs = SqsHelper(settings)

app = FastAPI(title="InferGate Jobs API", docs_url=None, redoc_url=None, openapi_url=None)


class CreateJobRequest(BaseModel):
    prompt: str = Field(min_length=1)
    model: str = "mock-llm-7b"
    max_tokens: int = Field(default=128, ge=1, le=8192)
    temperature: float = 0.0


def _extract_trace(traceparent: Optional[str]) -> tuple[str, str]:
    if traceparent and len(traceparent) == 55 and traceparent.startswith("00-"):
        tid = traceparent[3:35]
        if all(c in "0123456789abcdef" for c in tid) and any(c != "0" for c in tid):
            return tid, f"00-{tid}-{secrets.token_hex(8)}-01"
    tid = secrets.token_hex(16)
    return tid, f"00-{tid}-{secrets.token_hex(8)}-01"


def _tenant_from_headers(request: Request) -> str:
    explicit = request.headers.get("x-tenant-id")
    if explicit:
        return explicit
    api_key = request.headers.get("x-api-key")
    if api_key:
        return "tenant_" + hashlib.sha256(api_key.encode()).hexdigest()[:12]
    return "default"


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "jobs-api"}


@app.get("/readyz")
def readyz():
    try:
        with get_conn(settings.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
        return {"status": "ready", "postgres": "ok"}
    except Exception as exc:
        return JSONResponse(status_code=503, content={"status": "not_ready", "error": str(exc)})


@app.post("/v1/jobs")
def create_job(
    body: CreateJobRequest,
    request: Request,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    traceparent: Optional[str] = Header(default=None),
):
    if not idempotency_key:
        return JSONResponse(
            status_code=400,
            content={"error": "missing_idempotency_key", "message": "Idempotency-Key header is required"},
        )

    trace_id, child_tp = _extract_trace(traceparent)
    tenant_id = _tenant_from_headers(request)
    payload = body.model_dump()
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    with get_conn(settings.database_url) as conn:
        job, created_new, conflict = create_or_get_idempotent_job(
            conn=conn,
            tenant_id=tenant_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            payload=payload,
            trace_id=trace_id,
            max_attempts=settings.max_attempts,
        )

    if conflict:
        return JSONResponse(
            status_code=409,
            content={
                "error": "idempotency_conflict",
                "message": "Idempotency-Key already used with a different request payload",
                "existing_job_id": job["id"],
            },
            headers={"X-Trace-Id": trace_id, "traceparent": child_tp},
        )

    if created_new:
        sqs.send_job(
            body={
                "job_id": job["id"],
                "tenant_id": tenant_id,
                "trace_id": trace_id,
                "traceparent": child_tp,
                "payload": payload,
            },
            traceparent=child_tp,
        )
        log_json("INFO", "jobs-api", "job_enqueued", trace_id=trace_id, job_id=job["id"])

    response.headers["X-Trace-Id"] = trace_id
    response.headers["traceparent"] = child_tp
    return JSONResponse(
        status_code=202 if created_new else 200,
        content={"job": job, "idempotent_replay": not created_new},
        headers={"X-Trace-Id": trace_id, "traceparent": child_tp},
    )


@app.get("/v1/jobs/{job_id}")
def get_job_by_id(job_id: str, request: Request):
    tenant_id = _tenant_from_headers(request)
    try:
        with get_conn(settings.database_url) as conn:
            job = get_job(conn, job_id=job_id, tenant_id=tenant_id)
    except psycopg.errors.InvalidTextRepresentation:
        return JSONResponse(status_code=400, content={"error": "invalid_job_id", "message": "Invalid UUID"})

    if not job:
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "Job not found"})
    return {"job": job}


@app.get("/v1/jobs")
def list_tenant_jobs(
    request: Request,
    status: Optional[str] = Query(default=None),
    cursor: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    tenant_id = _tenant_from_headers(request)
    with get_conn(settings.database_url) as conn:
        items, next_cursor = list_jobs(
            conn=conn,
            tenant_id=tenant_id,
            status=status,
            cursor=cursor,
            limit=limit,
        )
    return {"items": items, "next_cursor": next_cursor}
