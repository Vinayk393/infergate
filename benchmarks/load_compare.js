import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';

const status200 = new Counter('status_200');
const status429 = new Counter('status_429');
const statusOther = new Counter('status_other');

const VUS = parseInt(__ENV.VUS || '50', 10);
const DURATION = __ENV.DURATION || '30s';
const TARGET_URL = __ENV.TARGET_URL || 'http://gateway-cpp:8080/v1/infer';
const API_KEY = __ENV.API_KEY || 'infergate-dev-key';
const BYPASS_CACHE = (__ENV.BYPASS_CACHE || 'true') === 'true';
const SUMMARY_PATH = __ENV.SUMMARY_PATH || '/results/summary.json';

export const options = {
  vus: VUS,
  duration: DURATION,
  noConnectionReuse: false,
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  const payload = JSON.stringify({
    prompt: `Benchmark prompt vu=${__VU} iter=${__ITER}`,
    model: 'mock-llm-7b',
    max_tokens: 32,
    bypass_cache: BYPASS_CACHE,
  });

  const params = {
    headers: {
      'Content-Type': 'application/json',
      'X-API-Key': API_KEY,
    },
    timeout: '5s',
  };

  const res = http.post(TARGET_URL, payload, params);
  if (res.status === 200) {
    status200.add(1);
  } else if (res.status === 429) {
    status429.add(1);
  } else {
    statusOther.add(1);
  }

  check(res, {
    'status is 200 or 429': (r) => r.status === 200 || r.status === 429,
  });
}

export function handleSummary(data) {
  const reqs = data.metrics.http_reqs ? data.metrics.http_reqs.values : {};
  const dur = data.metrics.http_req_duration ? data.metrics.http_req_duration.values : {};
  const c200 = data.metrics.status_200 ? data.metrics.status_200.values.count : 0;
  const c429 = data.metrics.status_429 ? data.metrics.status_429.values.count : 0;
  const cOther = data.metrics.status_other ? data.metrics.status_other.values.count : 0;
  const total = c200 + c429 + cOther;

  const summary = {
    target: TARGET_URL,
    vus: VUS,
    duration: DURATION,
    total_requests: total,
    rps: reqs.rate || 0,
    status_200: c200,
    status_429: c429,
    status_other: cOther,
    rate_429_pct: total > 0 ? (c429 / total) * 100.0 : 0,
    p50_ms: dur.med || 0,
    p95_ms: dur['p(95)'] || 0,
    p99_ms: dur['p(99)'] || 0,
    avg_ms: dur.avg || 0,
  };

  return {
    [SUMMARY_PATH]: JSON.stringify(summary, null, 2),
  };
}
