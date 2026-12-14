# InferGate Operational Runbook

## 1. High `429` Shed Rate (`infergate_rejected_429_total` spiking)
- **Symptom:** Clients receive `HTTP 429` with `Retry-After: 1`; `infergate_queue_depth` is at `MAX_QUEUE_DEPTH`.
- **Diagnosis:**
  1. Check `infergate_request_duration_ms` p95 in Grafana/Prometheus to see if upstream latency increased.
  2. Check `upstream-mock` (or model server) health and latency.
- **Mitigation:**
  - Accepted requests remain protected from tail-latency collapse by admission control.
  - Scale `gateway-cpp` replicas (HPA) or increase `WORKER_THREADS` if upstream has spare capacity.

## 2. Async Job Dead-Lettering (`status = dead_lettered`)
- **Symptom:** `worker-py` logs `job_dead_lettered` after 3 failed attempts; messages accumulate in `infergate-jobs-dlq`.
- **Diagnosis:**
  1. Inspect structured JSON logs filtered by `job_id` or `trace_id`.
  2. Verify upstream connectivity and error rate.
- **Mitigation:**
  1. Resolve upstream outage/timeout.
  2. Re-drive DLQ messages safely:
     ```bash
     docker compose exec worker-py python3 -m infergate_worker.cli replay-dlq --max-messages 100
     ```

## 3. Worker Crash Mid-Job
- **Symptom:** A worker process exits (`SIGKILL`/OOM) while a job is `running`.
- **Recovery:**
  - SQS visibility timeout (`VISIBILITY_TIMEOUT_SEC`) expires and redelivers the message.
  - `claim_job_for_execution` reclaims stale `running` jobs older than `STALE_RUNNING_SEC` atomically, while skipping any job already `completed` or `dead_lettered`.
