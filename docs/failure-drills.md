# InferGate Failure Drills (Observed Results)

All three failure drills were executed locally via `benchmarks/run_failure_drills.sh` against Docker Compose (`gateway-cpp`, `worker-py`, `jobs-api`, `upstream-mock`, Postgres, LocalStack SQS).

## Drill 1: Queue Saturation & `429` Backpressure
- **Injection:** 220 concurrent `POST /v1/infer` requests (`bypass_cache: true`) against `gateway-cpp` (`WORKER_THREADS=16`, `MAX_QUEUE_DEPTH=64`).
- **Observed Result:** `total=220 ok_200=132 shed_429=88 p95_accepted_ms=1272.12`
- **Verification:** Excess requests were shed immediately with `HTTP 429`, keeping accepted `200` requests bounded and fast.

## Drill 2: Upstream `500` Spike -> Exponential Backoff + DLQ + `replay-dlq`
- **Injection:** Set `upstream-mock` `error_rate=1.0` via `POST /admin/faults`, submitted async job `5c64b0ea-f802-4f8f-b71a-ee303f5d34aa`.
- **Observed Result:** Worker retried with exponential backoff + full jitter and transitioned job to `dead_lettered` in `infergate-jobs-dlq`.
- **Recovery:** Reset `error_rate=0.0` and ran `replay-dlq`: `{"timestamp": "2026-12-14T00:20:03.605914+00:00", "level": "INFO", "service": "worker-py", "trace_id": "7c8e2473c6696504a0d41e5b0eabceff", "job_id": "5c64b0ea-f802-4f8f-b71a-ee303f5d34aa", "attempt": null, "latency_ms": null, "message": "dlq_message_replayed"}
Replayed 1 DLQ message(s).` -> job `5c64b0ea-f802-4f8f-b71a-ee303f5d34aa` transitioned to `completed`.

## Drill 3: Worker `SIGKILL` Mid-Job -> Visibility Timeout Redelivery
- **Injection:** Set `upstream-mock` latency to `3000ms`, submitted async job `b73b76ba-587b-404d-b3fc-5f129b71c61d`, observed `status=running`, and sent `SIGKILL` to `worker-py`.
- **Recovery:** Restarted `worker-py` and reset latency to `15ms`. After SQS visibility timeout redelivery and stale-job reclamation, job `b73b76ba-587b-404d-b3fc-5f129b71c61d` transitioned to `completed`.
