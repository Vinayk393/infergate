import asyncio
import hashlib
import os
import random
import secrets
import time
import urllib.request
import json
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel

app = FastAPI(title="InferGate Upstream Mock", docs_url=None, redoc_url=None, openapi_url=None)


class Config:
    latency_ms: float = float(os.getenv("UPSTREAM_LATENCY_MS", "15"))
    error_rate: float = float(os.getenv("UPSTREAM_ERROR_RATE", "0.0"))
    timeout_rate: float = float(os.getenv("UPSTREAM_TIMEOUT_RATE", "0.0"))
    timeout_sleep_ms: float = float(os.getenv("UPSTREAM_TIMEOUT_SLEEP_MS", "5000"))


cfg = Config()


class InferRequest(BaseModel):
    prompt: str
    model: str = "mock-llm-7b"
    max_tokens: int = 128
    temperature: float = 0.0


class FaultConfig(BaseModel):
    latency_ms: Optional[float] = None
    error_rate: Optional[float] = None
    timeout_rate: Optional[float] = None
    timeout_sleep_ms: Optional[float] = None


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "upstream-mock"}


@app.get("/readyz")
async def readyz():
    return {"status": "ready", "service": "upstream-mock"}


@app.post("/admin/faults")
async def set_faults(body: FaultConfig):
    if body.latency_ms is not None:
        cfg.latency_ms = max(0.0, body.latency_ms)
    if body.error_rate is not None:
        cfg.error_rate = min(1.0, max(0.0, body.error_rate))
    if body.timeout_rate is not None:
        cfg.timeout_rate = min(1.0, max(0.0, body.timeout_rate))
    if body.timeout_sleep_ms is not None:
        cfg.timeout_sleep_ms = max(0.0, body.timeout_sleep_ms)
    return {
        "latency_ms": cfg.latency_ms,
        "error_rate": cfg.error_rate,
        "timeout_rate": cfg.timeout_rate,
        "timeout_sleep_ms": cfg.timeout_sleep_ms,
    }


@app.post("/v1/generate")
async def generate(
    req: InferRequest,
    response: Response,
    traceparent: Optional[str] = Header(default=None),
):
    start = time.perf_counter()
    start_ns = time.time_ns()

    if cfg.timeout_rate > 0.0 and random.random() < cfg.timeout_rate:
        await asyncio.sleep(cfg.timeout_sleep_ms / 1000.0)
        raise HTTPException(status_code=504, detail="upstream simulated timeout")

    if cfg.error_rate > 0.0 and random.random() < cfg.error_rate:
        if cfg.latency_ms > 0:
            await asyncio.sleep(cfg.latency_ms / 1000.0)
        raise HTTPException(status_code=500, detail="upstream simulated internal error")

    if cfg.latency_ms > 0:
        await asyncio.sleep(cfg.latency_ms / 1000.0)

    digest = hashlib.sha256(f"{req.model}:{req.prompt}".encode()).hexdigest()[:12]
    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

    if traceparent:
        response.headers["traceparent"] = traceparent
        otel_ep = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
        if otel_ep and len(traceparent) == 55 and traceparent.startswith("00-"):
            tid, pid = traceparent[3:35], traceparent[36:52]
            span_payload = json.dumps({
                "resourceSpans": [{
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "upstream-mock"}}]},
                    "scopeSpans": [{"scope": {"name": "infergate"}, "spans": [{
                        "traceId": tid,
                        "spanId": secrets.token_hex(8),
                        "parentSpanId": pid,
                        "name": "POST /v1/generate",
                        "kind": 2,
                        "startTimeUnixNano": str(start_ns),
                        "endTimeUnixNano": str(time.time_ns()),
                        "attributes": [{"key": "http.status_code", "value": {"intValue": 200}}],
                    }]}],
                }]
            }).encode()
            try:
                req_otel = urllib.request.Request(
                    f"{otel_ep}/v1/traces", data=span_payload, headers={"Content-Type": "application/json"}
                )
                urllib.request.urlopen(req_otel, timeout=0.3)
            except Exception:
                pass

    return {
        "model": req.model,
        "output": f"[mock:{req.model}:{digest}] Synthetic completion for prompt ({len(req.prompt)} chars)",
        "tokens_generated": min(req.max_tokens, 32),
        "upstream_latency_ms": elapsed_ms,
        "traceparent": traceparent,
    }
