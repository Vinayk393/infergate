"""Seed 50,000 synthetic rows into Postgres and capture EXPLAIN (ANALYZE, BUFFERS) before & after indexing."""
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import psycopg

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://infergate:infergate@postgres:5432/infergate"
).replace("postgresql+psycopg://", "postgresql://", 1)


def run_explain(cur, sql: str, params: tuple) -> str:
    cur.execute(f"EXPLAIN (ANALYZE, BUFFERS) {sql}", params)
    return "\n".join(row[0] for row in cur.fetchall())


def main() -> None:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "/docs/db-plans.md"
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS jobs_bench;")
            cur.execute(
                """
                CREATE TABLE jobs_bench (
                    id UUID PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt_count INT NOT NULL DEFAULT 0,
                    max_attempts INT NOT NULL DEFAULT 3,
                    payload_json JSONB NOT NULL,
                    result_json JSONB NULL,
                    error_message TEXT NULL,
                    trace_id TEXT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            conn.commit()

            print("Seeding 50,000 synthetic rows into jobs_bench...")
            base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
            statuses = ["pending", "running", "completed", "dead_lettered"]
            payload_str = json.dumps({"prompt": "synthetic benchmark", "model": "mock-llm-7b"})

            with cur.copy(
                "COPY jobs_bench (id, tenant_id, idempotency_key, request_hash, status, payload_json, created_at, updated_at) FROM STDIN"
            ) as copy:
                for i in range(50000):
                    tenant = f"tenant_{i % 25}"
                    idem = f"idem_{i:06d}"
                    rhash = f"hash_{i:06d}"
                    st = statuses[i % 4]
                    ts = base_ts + timedelta(seconds=i)
                    copy.write_row((str(uuid.uuid4()), tenant, idem, rhash, st, payload_str, ts, ts))
            conn.commit()
            cur.execute("ANALYZE jobs_bench;")
            conn.commit()

            q1 = "SELECT * FROM jobs_bench WHERE tenant_id = %s AND idempotency_key = %s;"
            p1 = ("tenant_5", "idem_025005")

            q2 = """
            SELECT * FROM jobs_bench
            WHERE tenant_id = %s AND status = %s AND created_at < %s
            ORDER BY created_at DESC, id DESC
            LIMIT 20;
            """
            p2 = ("tenant_5", "completed", base_ts + timedelta(seconds=49000))

            before_q1 = run_explain(cur, q1, p1)
            before_q2 = run_explain(cur, q2, p2)

            cur.execute(
                "ALTER TABLE jobs_bench ADD CONSTRAINT uq_jobs_bench_tenant_idem UNIQUE (tenant_id, idempotency_key);"
            )
            cur.execute(
                "CREATE INDEX idx_jobs_bench_tenant_status_created ON jobs_bench (tenant_id, status, created_at DESC, id DESC);"
            )
            conn.commit()
            cur.execute("ANALYZE jobs_bench;")
            conn.commit()

            after_q1 = run_explain(cur, q1, p1)
            after_q2 = run_explain(cur, q2, p2)

            cur.execute("DROP TABLE IF EXISTS jobs_bench;")
            conn.commit()

    doc = f"""# PostgreSQL Query Plans (`EXPLAIN (ANALYZE, BUFFERS)` on 50,000 Rows)

All plans below were captured directly against PostgreSQL using `worker-py/scripts/benchmark_db_plans.py` with 50,000 synthetic rows across 25 tenants.

## 1. Idempotency Lookup by `(tenant_id, idempotency_key)`

Query:
```sql
SELECT * FROM jobs_bench
WHERE tenant_id = 'tenant_5' AND idempotency_key = 'idem_025005';
```

### Before Indexing
```text
{before_q1}
```

### After `UNIQUE (tenant_id, idempotency_key)`
```text
{after_q1}
```

---

## 2. Cursor-Paginated Job Listing by `(tenant_id, status, created_at DESC)`

Query:
```sql
SELECT * FROM jobs_bench
WHERE tenant_id = 'tenant_5' AND status = 'completed' AND created_at < '...'
ORDER BY created_at DESC, id DESC
LIMIT 20;
```

### Before Indexing
```text
{before_q2}
```

### After `CREATE INDEX (tenant_id, status, created_at DESC, id DESC)`
```text
{after_q2}
```
"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write(doc)
    print(f"Wrote real EXPLAIN ANALYZE plans to {out_path}")


if __name__ == "__main__":
    main()
