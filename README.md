# InferGate

**InferGate** is a production-style **C++20 inference gateway**, **async SQS/PostgreSQL job worker**, and **benchmarking/observability platform**.

## Architecture

```mermaid
flowchart LR
    Client -->|POST /v1/infer| GW["gateway-cpp (C++20)<br/>Bounded Queue, Token Bucket, LRU Cache"]
    Client -->|POST /v1/jobs| GW
    GW -->|Sync + W3C traceparent| UP["upstream-mock (15ms deterministic)"]
    GW -->|Proxy /v1/jobs| JAPI["jobs-api (FastAPI)"]
    JAPI -->|Idempotent Insert| PG[("PostgreSQL + Alembic")]
    JAPI -->|Publish + traceparent| SQS["SQS + DLQ (LocalStack / AWS)"]
    SQS --> WK["worker-py (Exp Backoff + Jitter)"]
    WK -->|Atomic Claim & Result| PG
    WK -->|POST /v1/generate| UP
    GW -->|/metrics| PROM["Prometheus -> Grafana"]
    GW -->|OTLP/HTTP| OTEL["OTel Collector -> Jaeger"]
    WK -->|OTLP/HTTP| OTEL
```

## Verified Benchmark: `gateway-cpp` vs. `baseline-py`

Measured locally via `benchmarks/run_comparison.sh` (`k6`, 30s per stage, 1.0 CPU / 512 MB container limits, `upstream-mock` at 15 ms deterministic latency, `bypass_cache=true`, `WORKER_THREADS=16`, `MAX_QUEUE_DEPTH=64`):

| Service | VUs | RPS | p50 (ms) | p95 (ms) | p99 (ms) | 429 Rate (%) | Avg CPU (%) | Peak RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gateway-cpp` | 50 | 267.7 | 180.26 | 220.58 | 241.82 | 0 | 12.5 | 25.8 |
| `baseline-py` | 50 | 694.1 | 64.75 | 104.66 | 194.1 | 0 | 90.9 | 52.2 |
| `gateway-cpp` | 200 | 2640.8 | 41.17 | 323.99 | 328.46 | 89.46 | 42.9 | 31.8 |
| `baseline-py` | 200 | 6548.5 | 15.56 | 30.67 | 72.05 | 99.36 | 96.9 | 52.9 |
| `gateway-cpp` | 500 | 8191.6 | 42.07 | 97.35 | 346.91 | 96.88 | 103.8 | 40.1 |
| `baseline-py` | 500 | 6209.3 | 26.86 | 55.81 | 2715.24 | 98.91 | 102.0 | 60.1 |

> At 500 VUs, `gateway-cpp` sustained **8,191.6 RPS** with **346.91 ms p99** and **40.1 MB** peak RSS (0 timeouts), whereas `baseline-py` degraded to **2,715.24 ms p99** with `k6` request timeouts and **60.1 MB** peak RSS.

## Local Quickstart

```bash
# 1. Start core stack + observability (Jaeger :16686, Prometheus :9090, Grafana :3000)
docker compose --profile observability up -d --build

# 2. Sync inference (X-API-Key enforced when INFERGATE_API_KEY is set)
curl -X POST http://localhost:8080/v1/infer \
  -H "Content-Type: application/json" \
  -H "X-API-Key: infergate-dev-key" \
  -d '{"prompt":"Hello InferGate","max_tokens":32}'

# 3. Async job with Idempotency-Key
curl -X POST http://localhost:8080/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: infergate-dev-key" \
  -H "Idempotency-Key: req-001" \
  -d '{"prompt":"Async job"}'
```

## Verification & Documentation
- **PostgreSQL 50k-row `EXPLAIN (ANALYZE, BUFFERS)`:** [docs/db-plans.md](docs/db-plans.md)
- **Failure Drills (Queue Saturation, DLQ + Replay, Worker `SIGKILL`):** [docs/failure-drills.md](docs/failure-drills.md)
- **Operational Runbook:** [observability/RUNBOOK.md](observability/RUNBOOK.md)
- **Local Kubernetes (`kind`) Helm Chart:** [deploy/helm/README.md](deploy/helm/README.md)

## Cost-Safe AWS Demo (`deploy/aws/`)
- **No EKS** (~$73/mo control plane avoided) and **No RDS** by default.
- Provisions **SQS + DLQ** (1M free requests/month), **CloudWatch Log Group** (7-day retention), an **AWS $1 Budget Alert**, and an optional **`t3.micro` EC2** running `deploy/aws/docker-compose.aws-lite.yml` (`gateway-cpp`, `upstream-mock`, `worker-py` only—no Prometheus/Grafana/DB on `t3.micro`).
- **Billing Note:** Check AWS Free Tier/credit eligibility before applying (`enable_ec2_demo=true` uses a public IPv4 address at ~$3.65/mo). Run `./deploy/aws/terraform/destroy.sh` immediately after demoing.
