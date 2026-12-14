import base64
import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import psycopg
from psycopg.rows import dict_row


def get_conn(database_url: str) -> psycopg.Connection:
    url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    return psycopg.connect(url, row_factory=dict_row)


def _serialize_job(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["id"] = str(out["id"])
    for ts_key in ("created_at", "updated_at"):
        if isinstance(out.get(ts_key), datetime):
            out[ts_key] = out[ts_key].isoformat()
    return out


def create_or_get_idempotent_job(
    conn: psycopg.Connection,
    tenant_id: str,
    idempotency_key: str,
    request_hash: str,
    payload: Dict[str, Any],
    trace_id: str,
    max_attempts: int = 3,
) -> Tuple[Dict[str, Any], bool, bool]:
    """Returns (job_dict, created_new, conflict)."""
    job_id = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO jobs (
                id, tenant_id, idempotency_key, request_hash, status,
                attempt_count, max_attempts, payload_json, trace_id
            )
            VALUES (%s, %s, %s, %s, 'pending', 0, %s, %s::jsonb, %s)
            ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
            RETURNING *;
            """,
            (
                job_id,
                tenant_id,
                idempotency_key,
                request_hash,
                max_attempts,
                json.dumps(payload),
                trace_id,
            ),
        )
        inserted = cur.fetchone()
        if inserted is not None:
            conn.commit()
            return _serialize_job(inserted), True, False

        cur.execute(
            "SELECT * FROM jobs WHERE tenant_id = %s AND idempotency_key = %s;",
            (tenant_id, idempotency_key),
        )
        existing = cur.fetchone()
        conn.commit()
        if existing is None:
            raise RuntimeError("Idempotent lookup failed unexpectedly")
        if existing["request_hash"] != request_hash:
            return _serialize_job(existing), False, True
        return _serialize_job(existing), False, False


def get_job(conn: psycopg.Connection, job_id: str, tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with conn.cursor() as cur:
        if tenant_id:
            cur.execute("SELECT * FROM jobs WHERE id = %s AND tenant_id = %s;", (job_id, tenant_id))
        else:
            cur.execute("SELECT * FROM jobs WHERE id = %s;", (job_id,))
        row = cur.fetchone()
        return _serialize_job(row) if row else None


def encode_cursor(created_at_iso: str, job_id: str) -> str:
    raw = f"{created_at_iso}|{job_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str) -> Tuple[datetime, str]:
    raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
    ts_str, job_id = raw.split("|", 1)
    return datetime.fromisoformat(ts_str), job_id


def list_jobs(
    conn: psycopg.Connection,
    tenant_id: str,
    status: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = 20,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    limit = max(1, min(limit, 100))
    params: List[Any] = [tenant_id]
    clauses = ["tenant_id = %s"]
    if status:
        clauses.append("status = %s")
        params.append(status)
    if cursor:
        cur_ts, cur_id = decode_cursor(cursor)
        clauses.append("(created_at, id) < (%s, %s)")
        params.extend([cur_ts, cur_id])

    where_sql = " AND ".join(clauses)
    params.append(limit + 1)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT * FROM jobs
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT %s;
            """,
            params,
        )
        rows = cur.fetchall()

    has_more = len(rows) > limit
    items = [_serialize_job(r) for r in rows[:limit]]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = encode_cursor(last["created_at"], last["id"])
    return items, next_cursor


def claim_job_for_execution(
    conn: psycopg.Connection, job_id: str, stale_running_sec: int = 8
) -> Optional[Dict[str, Any]]:
    """Atomically transitions pending -> running, or reclaims stale running jobs after crash."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE jobs
            SET status = 'running',
                attempt_count = attempt_count + 1,
                updated_at = NOW()
            WHERE id = %s AND status = 'pending'
            RETURNING *;
            """,
            (job_id,),
        )
        row = cur.fetchone()
        if row is not None:
            conn.commit()
            return _serialize_job(row)

        # Check if stale running (worker crashed mid-job)
        cur.execute(
            """
            UPDATE jobs
            SET attempt_count = attempt_count + 1,
                updated_at = NOW()
            WHERE id = %s
              AND status = 'running'
              AND updated_at < NOW() - (%s || ' seconds')::interval
            RETURNING *;
            """,
            (job_id, str(stale_running_sec)),
        )
        reclaimed = cur.fetchone()
        conn.commit()
        return _serialize_job(reclaimed) if reclaimed else None


def mark_job_completed(conn: psycopg.Connection, job_id: str, result: Dict[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE jobs
            SET status = 'completed',
                result_json = %s::jsonb,
                error_message = NULL,
                updated_at = NOW()
            WHERE id = %s;
            """,
            (json.dumps(result), job_id),
        )
        conn.commit()


def mark_job_retry_pending(conn: psycopg.Connection, job_id: str, error_message: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE jobs
            SET status = 'pending',
                error_message = %s,
                updated_at = NOW()
            WHERE id = %s;
            """,
            (error_message[:1000], job_id),
        )
        conn.commit()


def mark_job_dead_lettered(conn: psycopg.Connection, job_id: str, error_message: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE jobs
            SET status = 'dead_lettered',
                error_message = %s,
                updated_at = NOW()
            WHERE id = %s;
            """,
            (error_message[:1000], job_id),
        )
        conn.commit()


def reset_job_for_replay(conn: psycopg.Connection, job_id: str) -> Optional[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE jobs
            SET status = 'pending',
                attempt_count = 0,
                error_message = NULL,
                updated_at = NOW()
            WHERE id = %s AND status = 'dead_lettered'
            RETURNING *;
            """,
            (job_id,),
        )
        row = cur.fetchone()
        conn.commit()
        return _serialize_job(row) if row else None
