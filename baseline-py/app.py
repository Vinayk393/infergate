import asyncio
import hashlib
import os
import secrets
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Dict, Optional, Tuple

import httpx
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

UPSTREAM_URL = os.getenv("UPSTREAM_URL", "http://upstream-mock:8001").rstrip("/")
API_KEY = os.getenv("INFERGATE_API_KEY", "")
WORKER_THREADS = int(os.getenv("WORKER_THREADS", "16"))
MAX_QUEUE_DEPTH = int(os.getenv("MAX_QUEUE_DEPTH", "64"))
RATE_LIMIT_RPS = float(os.getenv("RATE_LIMIT_RPS", "10000.0"))
RATE_LIMIT_BURST = float(os.getenv("RATE_LIMIT_BURST", "10000.0"))
CACHE_CAPACITY = int(os.getenv("CACHE_CAPACITY", "1024"))
CACHE_TTL_MS = int(os.getenv("CACHE_TTL_MS", "60000"))
UPSTREAM_TIMEOUT_MS = int(os.getenv("UPSTREAM_TIMEOUT_MS", "2000"))
MAX_PAYLOAD_BYTES = int(os.getenv("MAX_PAYLOAD_BYTES", "65536"))

DURATION_BUCKETS_MS = [1, 5, 10, 15, 25, 50, 100, 250, 500, 1000, 2500, 5000]


class TokenBucketRateLimiter:
    def __init__(self, rate_per_sec: float, burst_capacity: float):
        self.rate_per_sec = rate_per_sec
        self.burst_capacity = burst_capacity
        self.buckets: Dict[str, Tuple[float, float]] = {}

    def allow(self, key: str) -> bool:
        if self.rate_per_sec <= 0.0 or self.burst_capacity <= 0.0:
            return True
        now = time.monotonic()
        if key not in self.buckets:
            tokens = self.burst_capacity - 1.0
            if tokens < 0.0:
                return False
            self.buckets[key] = (tokens, now)
            return True

        tokens, last_refill = self.buckets[key]
        elapsed = now - last_refill
        if elapsed > 0.0:
            tokens = min(self.burst_capacity, tokens + elapsed * self.rate_per_sec)
            last_refill = now

        if tokens >= 1.0:
            self.buckets[key] = (tokens - 1.0, last_refill)
            return True
        self.buckets[key] = (tokens, last_refill)
        return False


class LruCache:
    def __init__(self, capacity: int, ttl_ms: int):
        self.capacity = capacity
        self.ttl_sec = ttl_ms / 1000.0
        self.items: OrderedDict[str, Tuple[dict, float]] = OrderedDict()

    def get(self, key: str) -> Optional[dict]:
        if self.capacity <= 0 or key not in self.items:
            return None
        val, expires_at = self.items[key]
        if self.ttl_sec > 0 and time.monotonic() >= expires_at:
            del self.items[key]
            return None
        self.items.move_to_end(key)
        return val

    def put(self, key: str, value: dict) -> None:
        if self.capacity <= 0:
            return
        expires_at = time.monotonic() + self.ttl_sec
        if key in self.items:
            self.items[key] = (value, expires_at)
            self.items.move_to_end(key)
            return
        if len(self.items) >= self.capacity:
            self.items.popitem(last=False)
        self.items[key] = (value, expires_at)


class Metrics:
    def __init__(self):
        self.requests_total = 0
        self.rejected_429_total = 0
        self.cache_hits_total = 0
        self.bucket_counts = [0] * len(DURATION_BUCKETS_MS)
        self.duration_count = 0
        self.duration_sum_ms = 0.0

    def observe_duration(self, ms: float) -> None:
        for i, b in enumerate(DURATION_BUCKETS_MS):
            if ms <= b:
                self.bucket_counts[i] += 1
        self.duration_count += 1
        self.duration_sum_ms += ms


rate_limiter = TokenBucketRateLimiter(RATE_LIMIT_RPS, RATE_LIMIT_BURST)
cache = LruCache(CACHE_CAPACITY, CACHE_TTL_MS)
metrics = Metrics()
worker_sem = asyncio.Semaphore(WORKER_THREADS)
in_flight_queued = 0
http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_client
    timeout = httpx.Timeout(UPSTREAM_TIMEOUT_MS / 1000.0)
    limits = httpx.Limits(max_connections=WORKER_THREADS * 2, max_keepalive_connections=WORKER_THREADS)
    http_client = httpx.AsyncClient(timeout=timeout, limits=limits)
    yield
    await http_client.aclose()


app = FastAPI(title="InferGate Baseline Python", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def is_authorized(request: Request) -> bool:
    if not API_KEY:
        return True
    if request.headers.get("x-api-key") == API_KEY:
        return True
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and auth[7:] == API_KEY:
        return True
    return False


def parse_or_generate_traceparent(header: Optional[str]) -> Tuple[str, str]:
    trace_id = ""
    if header and len(header) == 55 and header.startswith("00-") and header[35] == "-" and header[52] == "-":
        tid = header[3:35]
        sid = header[36:52]
        if all(c in "0123456789abcdef" for c in tid) and any(c != "0" for c in tid) and all(
            c in "0123456789abcdef" for c in sid
        ):
            trace_id = tid
    if not trace_id:
        trace_id = secrets.token_hex(16)
    span_id = secrets.token_hex(8)
    return trace_id, f"00-{trace_id}-{span_id}-01"


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "baseline-py"}


@app.get("/readyz")
async def readyz():
    try:
        r = await http_client.get(f"{UPSTREAM_URL}/readyz", timeout=0.5)
        if r.status_code == 200:
            return {"status": "ready", "upstream": "ok"}
    except Exception:
        pass
    return JSONResponse(status_code=503, content={"status": "not_ready", "upstream": "unreachable"})


@app.get("/metrics")
async def get_metrics(request: Request):
    if not is_authorized(request):
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Invalid or missing API key"})

    queue_depth = max(0, in_flight_queued - WORKER_THREADS)
    lines = [
        "# HELP infergate_requests_total Total /v1/infer requests received",
        "# TYPE infergate_requests_total counter",
        f"infergate_requests_total {metrics.requests_total}",
        "",
        "# HELP infergate_rejected_429_total Total requests rejected with HTTP 429",
        "# TYPE infergate_rejected_429_total counter",
        f"infergate_rejected_429_total {metrics.rejected_429_total}",
        "",
        "# HELP infergate_cache_hits_total Total LRU cache hits",
        "# TYPE infergate_cache_hits_total counter",
        f"infergate_cache_hits_total {metrics.cache_hits_total}",
        "",
        "# HELP infergate_queue_depth Current bounded worker queue depth",
        "# TYPE infergate_queue_depth gauge",
        f"infergate_queue_depth {queue_depth}",
        "",
        "# HELP infergate_request_duration_ms Request duration histogram in milliseconds",
        "# TYPE infergate_request_duration_ms histogram",
    ]
    for b, cnt in zip(DURATION_BUCKETS_MS, metrics.bucket_counts):
        lines.append(f'infergate_request_duration_ms_bucket{{le="{b}"}} {cnt}')
    lines.append(f'infergate_request_duration_ms_bucket{{le="+Inf"}} {metrics.duration_count}')
    lines.append(f"infergate_request_duration_ms_sum {metrics.duration_sum_ms:.3f}")
    lines.append(f"infergate_request_duration_ms_count {metrics.duration_count}")
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")


@app.post("/v1/infer")
async def infer(request: Request, response: Response, traceparent: Optional[str] = Header(default=None)):
    global in_flight_queued
    req_start = time.perf_counter()
    metrics.requests_total += 1

    def finish_ms() -> float:
        ms = (time.perf_counter() - req_start) * 1000.0
        metrics.observe_duration(ms)
        return ms

    if not is_authorized(request):
        finish_ms()
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Invalid or missing X-API-Key"})

    raw_body = await request.body()
    if len(raw_body) > MAX_PAYLOAD_BYTES:
        finish_ms()
        return JSONResponse(status_code=413, content={"error": "payload_too_large", "message": "Request body exceeds max payload size"})

    try:
        body = await request.json()
    except Exception:
        finish_ms()
        return JSONResponse(status_code=400, content={"error": "invalid_json", "message": "Malformed JSON body"})

    if not isinstance(body, dict) or not isinstance(body.get("prompt"), str) or not body["prompt"]:
        finish_ms()
        return JSONResponse(status_code=400, content={"error": "validation_error", "message": "'prompt' must be a non-empty string"})

    prompt = body["prompt"]
    model = body.get("model", "mock-llm-7b")
    max_tokens = body.get("max_tokens", 128)
    temperature = float(body.get("temperature", 0.0))
    bypass_cache = bool(body.get("bypass_cache", False))

    if not isinstance(max_tokens, int) or max_tokens <= 0 or max_tokens > 8192:
        finish_ms()
        return JSONResponse(status_code=400, content={"error": "validation_error", "message": "'max_tokens' must be between 1 and 8192"})

    trace_id, child_tp = parse_or_generate_traceparent(traceparent)

    client_key = f"key:{request.headers.get('x-api-key')}" if request.headers.get("x-api-key") else f"ip:{request.client.host if request.client else 'unknown'}"
    if not rate_limiter.allow(client_key):
        metrics.rejected_429_total += 1
        finish_ms()
        return JSONResponse(
            status_code=429,
            content={"error": "rate_limited", "message": "Rate limit exceeded"},
            headers={"Retry-After": "1", "X-Trace-Id": trace_id, "traceparent": child_tp},
        )

    cache_key = hashlib.sha256(f"{model}\n{max_tokens}\n{temperature:.4f}\n{prompt}".encode()).hexdigest()
    if not bypass_cache:
        cached = cache.get(cache_key)
        if cached is not None:
            metrics.cache_hits_total += 1
            total_ms = finish_ms()
            out = dict(cached)
            out["cached"] = True
            out["trace_id"] = trace_id
            out["gateway_latency_ms"] = total_ms
            response.headers["X-Trace-Id"] = trace_id
            response.headers["traceparent"] = child_tp
            return out

    if in_flight_queued >= WORKER_THREADS + MAX_QUEUE_DEPTH:
        metrics.rejected_429_total += 1
        finish_ms()
        return JSONResponse(
            status_code=429,
            content={"error": "queue_full", "message": "Worker queue saturated, retry later"},
            headers={"Retry-After": "1", "X-Trace-Id": trace_id, "traceparent": child_tp},
        )

    in_flight_queued += 1
    try:
        async with worker_sem:
            upstream_payload = {
                "prompt": prompt,
                "model": model,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            try:
                r = await http_client.post(
                    f"{UPSTREAM_URL}/v1/generate",
                    json=upstream_payload,
                    headers={"traceparent": child_tp},
                )
            except httpx.TimeoutException:
                finish_ms()
                return JSONResponse(
                    status_code=504,
                    content={"error": "upstream_timeout", "message": "Upstream request timed out", "trace_id": trace_id},
                    headers={"X-Trace-Id": trace_id, "traceparent": child_tp},
                )
            except httpx.HTTPError:
                finish_ms()
                return JSONResponse(
                    status_code=502,
                    content={"error": "upstream_unreachable", "message": "Failed to connect to upstream", "trace_id": trace_id},
                    headers={"X-Trace-Id": trace_id, "traceparent": child_tp},
                )

            if r.status_code >= 500:
                finish_ms()
                status = 504 if r.status_code == 504 else 502
                return JSONResponse(
                    status_code=status,
                    content={"error": "upstream_error", "message": f"Upstream returned HTTP {r.status_code}", "trace_id": trace_id},
                    headers={"X-Trace-Id": trace_id, "traceparent": child_tp},
                )

            out = r.json()
    finally:
        in_flight_queued -= 1

    total_ms = finish_ms()
    if not bypass_cache:
        cache.put(cache_key, out)

    result = dict(out)
    result["cached"] = False
    result["trace_id"] = trace_id
    result["gateway_latency_ms"] = total_ms
    response.headers["X-Trace-Id"] = trace_id
    response.headers["traceparent"] = child_tp
    return result
