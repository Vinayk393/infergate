import os
import secrets
import time
from typing import Optional, Tuple

import httpx


def parse_traceparent(header: Optional[str]) -> Tuple[str, str]:
    if header and len(header) == 55 and header.startswith("00-"):
        return header[3:35], header[36:52]
    return "", ""


def emit_span(
    service_name: str,
    span_name: str,
    traceparent: Optional[str],
    start_ns: int,
    end_ns: int,
    http_status: int = 200,
) -> Optional[str]:
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
    if not endpoint:
        return None
    trace_id, parent_span_id = parse_traceparent(traceparent)
    if not trace_id:
        return None
    span_id = secrets.token_hex(8)
    span_obj = {
        "traceId": trace_id,
        "spanId": span_id,
        "parentSpanId": parent_span_id,
        "name": span_name,
        "kind": 2,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": [{"key": "http.status_code", "value": {"intValue": http_status}}],
    }
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": service_name}}]
                },
                "scopeSpans": [{"scope": {"name": "infergate"}, "spans": [span_obj]}],
            }
        ]
    }
    try:
        httpx.post(f"{endpoint}/v1/traces", json=payload, timeout=0.5)
    except Exception:
        pass
    return f"00-{trace_id}-{span_id}-01"


def now_ns() -> int:
    return time.time_ns()
