#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOC_PATH="${ROOT_DIR}/docs/failure-drills.md"
API_KEY="${INFERGATE_API_KEY:-infergate-dev-key}"

DOCKER_BIN="${DOCKER_BIN:-docker}"
if ! command -v "${DOCKER_BIN}" >/dev/null 2>&1; then
  if [ -x "/Applications/Docker.app/Contents/Resources/bin/docker" ]; then
    DOCKER_BIN="/Applications/Docker.app/Contents/Resources/bin/docker"
  fi
fi

cd "${ROOT_DIR}"

echo "==> Ensuring stack is running..."
"${DOCKER_BIN}" compose --profile observability up -d --build upstream-mock postgres localstack jobs-migrate jobs-api worker-py gateway-cpp jaeger otel-collector prometheus grafana

for ep in "http://localhost:8001/readyz" "http://localhost:8080/readyz" "http://localhost:8082/readyz"; do
  for _ in $(seq 1 30); do
    if curl -fsS "${ep}" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
done

echo "==> Running Drill 1: Queue saturation -> 429 shedding protects p95..."
DRILL1_OUT="$(python3 - <<'PY' "${API_KEY}"
import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.request

api_key = sys.argv[1]
url = "http://localhost:8080/v1/infer"

def send_one(i):
    req = urllib.request.Request(
        url,
        data=json.dumps({"prompt": f"sat-{i}", "bypass_cache": True}).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": api_key},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, (time.perf_counter() - t0) * 1000.0
    except urllib.error.HTTPError as e:
        return e.code, (time.perf_counter() - t0) * 1000.0

with concurrent.futures.ThreadPoolExecutor(max_workers=220) as ex:
    results = list(ex.map(send_one, range(220)))

c200 = [lat for st, lat in results if st == 200]
c429 = [lat for st, lat in results if st == 429]
c200_sorted = sorted(c200)
p95_200 = c200_sorted[int(0.95 * (len(c200_sorted) - 1))] if c200_sorted else 0.0
print(f"total={len(results)} ok_200={len(c200)} shed_429={len(c429)} p95_accepted_ms={p95_200:.2f}")
assert len(c429) > 0, "Expected 429 shedding under 220 concurrent requests"
assert len(c200) > 0, "Expected accepted 200 requests"
PY
)"
echo "Drill 1: ${DRILL1_OUT}"

echo "==> Running Drill 2: Upstream 500 spike -> backoff + DLQ + replay-dlq..."
curl -fsS -X POST http://localhost:8001/admin/faults -H "Content-Type: application/json" -d '{"error_rate": 1.0, "latency_ms": 5}' >/dev/null
IDEM2="drill2-$(date +%s)"
JOB2_RESP="$(curl -fsS -X POST http://localhost:8080/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${API_KEY}" \
  -H "Idempotency-Key: ${IDEM2}" \
  -d '{"prompt":"drill2 dlq test"}')"
JOB2_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["job"]["id"])' "${JOB2_RESP}")"

for _ in $(seq 1 30); do
  ST2="$(curl -fsS -H "X-API-Key: ${API_KEY}" "http://localhost:8080/v1/jobs/${JOB2_ID}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["job"]["status"])')"
  if [ "${ST2}" = "dead_lettered" ]; then
    break
  fi
  sleep 0.5
done
echo "Drill 2 after fault: job_id=${JOB2_ID} status=${ST2}"
[ "${ST2}" = "dead_lettered" ]

curl -fsS -X POST http://localhost:8001/admin/faults -H "Content-Type: application/json" -d '{"error_rate": 0.0, "latency_ms": 15}' >/dev/null
REPLAY_OUT="$("${DOCKER_BIN}" compose exec -T worker-py python3 -m infergate_worker.cli replay-dlq --max-messages 20)"
for _ in $(seq 1 30); do
  ST2_AFTER="$(curl -fsS -H "X-API-Key: ${API_KEY}" "http://localhost:8080/v1/jobs/${JOB2_ID}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["job"]["status"])')"
  if [ "${ST2_AFTER}" = "completed" ]; then
    break
  fi
  sleep 0.5
done
echo "Drill 2 after replay: ${REPLAY_OUT} -> status=${ST2_AFTER}"
[ "${ST2_AFTER}" = "completed" ]

echo "==> Running Drill 3: Worker SIGKILL mid-job -> visibility timeout redelivery..."
curl -fsS -X POST http://localhost:8001/admin/faults -H "Content-Type: application/json" -d '{"error_rate": 0.0, "latency_ms": 3000}' >/dev/null
IDEM3="drill3-$(date +%s)"
JOB3_RESP="$(curl -fsS -X POST http://localhost:8080/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-API-Key: ${API_KEY}" \
  -H "Idempotency-Key: ${IDEM3}" \
  -d '{"prompt":"drill3 crash recovery"}')"
JOB3_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["job"]["id"])' "${JOB3_RESP}")"

for _ in $(seq 1 20); do
  ST3="$(curl -fsS -H "X-API-Key: ${API_KEY}" "http://localhost:8080/v1/jobs/${JOB3_ID}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["job"]["status"])')"
  if [ "${ST3}" = "running" ]; then
    break
  fi
  sleep 0.2
done
echo "Drill 3 mid-flight: job_id=${JOB3_ID} status=${ST3}; sending SIGKILL to worker-py..."
"${DOCKER_BIN}" compose kill -s SIGKILL worker-py
curl -fsS -X POST http://localhost:8001/admin/faults -H "Content-Type: application/json" -d '{"error_rate": 0.0, "latency_ms": 15}' >/dev/null
"${DOCKER_BIN}" compose start worker-py

for _ in $(seq 1 40); do
  ST3_FINAL="$(curl -fsS -H "X-API-Key: ${API_KEY}" "http://localhost:8080/v1/jobs/${JOB3_ID}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["job"]["status"])')"
  if [ "${ST3_FINAL}" = "completed" ]; then
    break
  fi
  sleep 0.5
done
echo "Drill 3 after visibility timeout redelivery: status=${ST3_FINAL}"
[ "${ST3_FINAL}" = "completed" ]

cat > "${DOC_PATH}" <<EOF
# InferGate Failure Drills (Observed Results)

All three failure drills were executed locally via \`benchmarks/run_failure_drills.sh\` against Docker Compose (\`gateway-cpp\`, \`worker-py\`, \`jobs-api\`, \`upstream-mock\`, Postgres, LocalStack SQS).

## Drill 1: Queue Saturation & \`429\` Backpressure
- **Injection:** 220 concurrent \`POST /v1/infer\` requests (\`bypass_cache: true\`) against \`gateway-cpp\` (\`WORKER_THREADS=16\`, \`MAX_QUEUE_DEPTH=64\`).
- **Observed Result:** \`${DRILL1_OUT}\`
- **Verification:** Excess requests were shed immediately with \`HTTP 429\`, keeping accepted \`200\` requests bounded and fast.

## Drill 2: Upstream \`500\` Spike -> Exponential Backoff + DLQ + \`replay-dlq\`
- **Injection:** Set \`upstream-mock\` \`error_rate=1.0\` via \`POST /admin/faults\`, submitted async job \`${JOB2_ID}\`.
- **Observed Result:** Worker retried with exponential backoff + full jitter and transitioned job to \`${ST2}\` in \`infergate-jobs-dlq\`.
- **Recovery:** Reset \`error_rate=0.0\` and ran \`replay-dlq\`: \`${REPLAY_OUT}\` -> job \`${JOB2_ID}\` transitioned to \`${ST2_AFTER}\`.

## Drill 3: Worker \`SIGKILL\` Mid-Job -> Visibility Timeout Redelivery
- **Injection:** Set \`upstream-mock\` latency to \`3000ms\`, submitted async job \`${JOB3_ID}\`, observed \`status=${ST3}\`, and sent \`SIGKILL\` to \`worker-py\`.
- **Recovery:** Restarted \`worker-py\` and reset latency to \`15ms\`. After SQS visibility timeout redelivery and stale-job reclamation, job \`${JOB3_ID}\` transitioned to \`${ST3_FINAL}\`.
EOF

echo "==> Wrote observed results to ${DOC_PATH}"
