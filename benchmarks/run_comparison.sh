#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RESULTS_DIR="${ROOT_DIR}/benchmarks/results"
mkdir -p "${RESULTS_DIR}"

DOCKER_BIN="${DOCKER_BIN:-docker}"
if ! command -v "${DOCKER_BIN}" >/dev/null 2>&1; then
  if [ -x "/Applications/Docker.app/Contents/Resources/bin/docker" ]; then
    DOCKER_BIN="/Applications/Docker.app/Contents/Resources/bin/docker"
  fi
fi

API_KEY="${INFERGATE_API_KEY:-infergate-dev-key}"
DURATION="${BENCH_DURATION:-30s}"
VUS_LIST="${BENCH_VUS:-50 200 500}"

cd "${ROOT_DIR}"

echo "==> Starting upstream-mock, gateway-cpp, and baseline-py..."
"${DOCKER_BIN}" compose up -d --build upstream-mock gateway-cpp baseline-py

wait_ready() {
  local url="$1"
  local name="$2"
  for _ in $(seq 1 30); do
    if curl -fsS "${url}" >/dev/null 2>&1; then
      echo "==> ${name} is ready."
      return 0
    fi
    sleep 1
  done
  echo "ERROR: ${name} did not become ready at ${url}" >&2
  exit 1
}

wait_ready "http://localhost:8001/readyz" "upstream-mock"
wait_ready "http://localhost:8080/readyz" "gateway-cpp"
wait_ready "http://localhost:8081/readyz" "baseline-py"

NETWORK_NAME="$("${DOCKER_BIN}" inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}' "$("${DOCKER_BIN}" compose ps -q gateway-cpp)")"
echo "==> Using Docker network: ${NETWORK_NAME}"

run_k6() {
  local target_url="$1"
  local vus="$2"
  local dur="$3"
  local summary_file="$4"

  "${DOCKER_BIN}" run --rm \
    --network "${NETWORK_NAME}" \
    -v "${ROOT_DIR}/benchmarks:/scripts:ro" \
    -v "${RESULTS_DIR}:/results" \
    -e "TARGET_URL=${target_url}" \
    -e "API_KEY=${API_KEY}" \
    -e "VUS=${vus}" \
    -e "DURATION=${dur}" \
    -e "BYPASS_CACHE=true" \
    -e "SUMMARY_PATH=/results/${summary_file}" \
    grafana/k6:latest run --quiet /scripts/load_compare.js
}

sample_stats() {
  local container_id="$1"
  local out_file="$2"
  : > "${out_file}"
  while true; do
    "${DOCKER_BIN}" stats --no-stream --format "{{.CPUPerc}},{{.MemUsage}}" "${container_id}" >> "${out_file}" 2>/dev/null || true
    sleep 1
  done
}

echo "==> Warming up gateway-cpp and baseline-py (5s @ 20 VUs)..."
run_k6 "http://gateway-cpp:8080/v1/infer" 20 "5s" "warmup_cpp.json"
run_k6 "http://baseline-py:8081/v1/infer" 20 "5s" "warmup_py.json"

for service in gateway-cpp baseline-py; do
  if [ "${service}" = "gateway-cpp" ]; then
    target="http://gateway-cpp:8080/v1/infer"
  else
    target="http://baseline-py:8081/v1/infer"
  fi
  cid="$("${DOCKER_BIN}" compose ps -q "${service}")"

  for vus in ${VUS_LIST}; do
    echo "==> Benchmarking ${service} at ${vus} VUs for ${DURATION}..."
    stats_file="${RESULTS_DIR}/${service}_${vus}vus_stats.txt"
    sample_stats "${cid}" "${stats_file}" &
    sampler_pid=$!
    trap "kill ${sampler_pid} 2>/dev/null || true" EXIT

    run_k6 "${target}" "${vus}" "${DURATION}" "${service}_${vus}vus.json"

    kill "${sampler_pid}" 2>/dev/null || true
    wait "${sampler_pid}" 2>/dev/null || true
    trap - EXIT
  done
done

python3 - <<'PY' "${RESULTS_DIR}" "${VUS_LIST}"
import json
import os
import re
import sys

results_dir = sys.argv[1]
vus_list = sys.argv[2].split()

def parse_stats(path):
    cpus, mems_mb = [], []
    if not os.path.exists(path):
        return 0.0, 0.0
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split(",")
            if len(parts) < 2:
                continue
            cpu_str = parts[0].replace("%", "").strip()
            mem_str = parts[1].split("/")[0].strip()
            try:
                cpus.append(float(cpu_str))
            except ValueError:
                pass
            m = re.match(r"([0-9.]+)\s*([KMG]i?B)", mem_str, re.I)
            if m:
                val = float(m.group(1))
                unit = m.group(2).lower()
                if unit.startswith("k"):
                    val /= 1024.0
                elif unit.startswith("g"):
                    val *= 1024.0
                mems_mb.append(val)
    avg_cpu = sum(cpus) / len(cpus) if cpus else 0.0
    peak_mem = max(mems_mb) if mems_mb else 0.0
    return round(avg_cpu, 1), round(peak_mem, 1)

rows = []
for vus in vus_list:
    for service in ["gateway-cpp", "baseline-py"]:
        jpath = os.path.join(results_dir, f"{service}_{vus}vus.json")
        spath = os.path.join(results_dir, f"{service}_{vus}vus_stats.txt")
        with open(jpath) as f:
            d = json.load(f)
        avg_cpu, peak_mem = parse_stats(spath)
        rows.append({
            "service": service,
            "vus": int(vus),
            "rps": round(d["rps"], 1),
            "p50_ms": round(d["p50_ms"], 2),
            "p95_ms": round(d["p95_ms"], 2),
            "p99_ms": round(d["p99_ms"], 2),
            "rate_429_pct": round(d["rate_429_pct"], 2),
            "status_200": d["status_200"],
            "status_429": d["status_429"],
            "avg_cpu_pct": avg_cpu,
            "peak_rss_mb": peak_mem,
        })

with open(os.path.join(results_dir, "comparison_summary.json"), "w") as f:
    json.dump(rows, f, indent=2)

md_lines = [
    "# Phase 1 Benchmark Comparison: gateway-cpp vs baseline-py",
    "",
    "| Service | VUs | RPS | p50 (ms) | p95 (ms) | p99 (ms) | 429 Rate (%) | Avg CPU (%) | Peak RSS (MB) |",
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
]
for r in rows:
    md_lines.append(
        f"| `{r['service']}` | {r['vus']} | {r['rps']} | {r['p50_ms']} | {r['p95_ms']} | {r['p99_ms']} | {r['rate_429_pct']} | {r['avg_cpu_pct']} | {r['peak_rss_mb']} |"
    )

md_path = os.path.join(results_dir, "comparison_summary.md")
with open(md_path, "w") as f:
    f.write("\n".join(md_lines) + "\n")

print("\n".join(md_lines))
PY
