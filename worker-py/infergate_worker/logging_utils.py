import json
import sys
from datetime import datetime, timezone
from typing import Any, Optional


def log_json(
    level: str,
    service: str,
    message: str,
    trace_id: Optional[str] = None,
    job_id: Optional[str] = None,
    attempt: Optional[int] = None,
    latency_ms: Optional[float] = None,
    **extra: Any,
) -> None:
    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level.upper(),
        "service": service,
        "trace_id": trace_id or "",
        "job_id": job_id or "",
        "attempt": attempt,
        "latency_ms": round(latency_ms, 2) if latency_ms is not None else None,
        "message": message,
    }
    record.update(extra)
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()
