<p align="center">
  <img src="docs/assets/hero-banner.png" alt="InferGate — C++20 Inference Gateway & Async Job Platform" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/C%2B%2B-20-00599C?style=flat-square&logo=cplusplus" alt="C++20" />
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/CI-ASan%20%7C%20TSan%20%7C%20pytest%20%7C%20k6-2ea44f?style=flat-square" alt="CI" />
  <img src="https://img.shields.io/badge/Observability-OTel%20%7C%20Prometheus%20%7C%20Grafana-E6522C?style=flat-square" alt="Observability" />
  <img src="https://img.shields.io/badge/Deploy-Helm%20%7C%20Terraform-7B42BC?style=flat-square" alt="Deploy" />
</p>

**InferGate is a production-style C++20 inference gateway and async SQS/PostgreSQL job platform with end-to-end OpenTelemetry tracing, Prometheus metrics, and reproducible `k6` load benchmarks.**

---

## What it does

- **Synchronous Gateway (`gateway-cpp`):** Enforces `X-API-Key` auth, per-key token-bucket rate limiting, SHA-256 LRU response caching with TTL, and a bounded MPMC worker queue (`HTTP 429` + `Retry-After: 1` backpressure) in C++20.
- **Asynchronous Job Pipeline (`jobs-api` + `worker-py`):** Accepts idempotent `POST /v1/jobs` requests (`409 Conflict` on payload mismatch), persists state in PostgreSQL (Alembic), dispatches via SQS (LocalStack / AWS), and executes with atomic conditional claims, exponential backoff + full jitter, and DLQ `replay-dlq` recovery.
- **Cross-Language Observability:** Propagates W3C `traceparent` headers across C++ and Python services to Jaeger via OpenTelemetry Collector, and exposes `/metrics` for Prometheus and Grafana.

---

## Architecture

<p align="center">
  <img src="docs/assets/architecture.svg" alt="InferGate Architecture Diagram" width="100%" />
</p>

<details>
<summary>Editable Mermaid source</summary>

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

</details>

---

## Performance

Measured locally via [`benchmarks/run_comparison.sh`](benchmarks/run_comparison.sh) (`k6`, 30s per stage, `1.0` CPU / `512 MB` Docker limits, `upstream-mock` at **15 ms deterministic latency**, `bypass_cache=true`, `WORKER_THREADS=16`, `MAX_QUEUE_DEPTH=64`):

<p align="center">
  <img src="docs/assets/benchmark-chart.png" alt="gateway-cpp vs baseline-py Benchmark Chart" width="100%" />
</p>

> **Saturated / Load-Shedding Regime Note:** At **200** and **500 VUs**, both gateways exceed their `16` worker + `64` queue slots (`80` total capacity), so total RPS reflects fast `HTTP 429` admission-control shedding rather than unqualified `200 OK` model throughput. Under 500 VUs, `gateway-cpp` sustained **8,191.6 RPS** (`346.91 ms` p99, `40.1 MB` peak RSS, **0 timeouts/errors**), whereas `baseline-py` degraded to **2,715.24 ms** p99 with **1,314 `k6` timeouts/errors (`0.69%`)** and `60.1 MB` peak RSS.

| Service | VUs | RPS | p50 (ms) | p95 (ms) | p99 (ms) | 429 Rate (%) | Timeouts/Err | Avg CPU (%) | Peak RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gateway-cpp` | 50 | 267.7 | 180.26 | 220.58 | 241.82 | 0 | 0 | 12.5 | 25.8 |
| `baseline-py` | 50 | 694.1 | 64.75 | 104.66 | 194.10 | 0 | 0 | 90.9 | 52.2 |
| `gateway-cpp` | 200 | 2640.8 | 41.17 | 323.99 | 328.46 | 89.46 | 0 | 42.9 | 31.8 |
| `baseline-py` | 200 | 6548.5 | 15.56 | 30.67 | 72.05 | 99.36 | 0 | 96.9 | 52.9 |
| `gateway-cpp` | 500 | 8191.6 | 42.07 | 97.35 | 346.91 | 96.88 | 0 | 103.8 | 40.1 |
| `baseline-py` | 500 | 6209.3 | 26.86 | 55.81 | 2715.24 | 98.91 | 1,314 (0.69%) | 102.0 | 60.1 |

---

## Run locally

```bash
# 1. Start core stack + observability (Jaeger :16686, Prometheus :9090, Grafana :3000)
docker compose --profile observability up -d --build

# 2. Synchronous inference (X-API-Key enforced when INFERGATE_API_KEY is set)
curl -X POST http://localhost:8080/v1/infer \
  -H "Content-Type: application/json" \
  -H "X-API-Key: infergate-dev-key" \
  -d '{"prompt":"Hello InferGate","max_tokens":32}'

# 3. Asynchronous job with Idempotency-Key
curl -X POST http://localhost:8080/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: infergate-dev-key" \
  -H "Idempotency-Key: req-001" \
  -d '{"prompt":"Async job"}'
```

*(When stopping the stack, run `docker compose --profile observability down` without `-v` to preserve Postgres and Grafana volumes.)*

---

## Operational evidence

- **PostgreSQL 50k-row `EXPLAIN (ANALYZE, BUFFERS)`:** [docs/db-plans.md](docs/db-plans.md) — Idempotency lookup reduced from `4.555 ms` (`Seq Scan`) to `0.075 ms` (`Index Scan`); cursor pagination reduced from `5.387 ms` (`Seq Scan` + `Sort`) to `0.104 ms` (`Index Scan`).
- **Failure Drills (Observed Outputs):** [docs/failure-drills.md](docs/failure-drills.md) — Queue saturation `429` shedding, upstream `500` -> DLQ -> `replay-dlq`, and worker `SIGKILL` visibility-timeout recovery.
- **Operational Runbook:** [observability/RUNBOOK.md](observability/RUNBOOK.md)
- **Local Kubernetes (`kind`) Helm Chart:** [deploy/helm/README.md](deploy/helm/README.md) (`helm lint` & `helm template` validated).
- **Cost-Safe AWS Demo (`deploy/aws/`):** Terraform (`fmt`/`validate` checked) for SQS + DLQ, 7-day CloudWatch Log Group, `$1` AWS Budget Alert, and optional `t3.micro` (`docker-compose.aws-lite.yml` — **no EKS**, **no RDS**, **no Grafana on EC2**). Check Free Tier/credit eligibility before applying (`enable_ec2_demo=true` uses a public IPv4 at ~$3.65/mo) and run `./deploy/aws/terraform/destroy.sh` immediately after demoing.
