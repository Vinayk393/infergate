# PostgreSQL Query Plans (`EXPLAIN (ANALYZE, BUFFERS)` on 50,000 Rows)

All plans below were captured directly against PostgreSQL using `worker-py/scripts/benchmark_db_plans.py` with 50,000 synthetic rows across 25 tenants.

## 1. Idempotency Lookup by `(tenant_id, idempotency_key)`

Query:
```sql
SELECT * FROM jobs_bench
WHERE tenant_id = 'tenant_5' AND idempotency_key = 'idem_025005';
```

### Before Indexing
```text
Seq Scan on jobs_bench  (cost=0.00..1974.00 rows=1 width=241) (actual time=2.398..4.532 rows=1 loops=1)
  Filter: ((tenant_id = 'tenant_5'::text) AND (idempotency_key = 'idem_025005'::text))
  Rows Removed by Filter: 49999
  Buffers: shared hit=1224
Planning:
  Buffers: shared hit=58
Planning Time: 0.380 ms
Execution Time: 4.555 ms
```

### After `UNIQUE (tenant_id, idempotency_key)`
```text
Index Scan using uq_jobs_bench_tenant_idem on jobs_bench  (cost=0.41..8.43 rows=1 width=240) (actual time=0.040..0.041 rows=1 loops=1)
  Index Cond: ((tenant_id = 'tenant_5'::text) AND (idempotency_key = 'idem_025005'::text))
  Buffers: shared hit=1 read=3
Planning:
  Buffers: shared hit=53 read=2
Planning Time: 0.450 ms
Execution Time: 0.075 ms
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
Limit  (cost=2112.04..2112.09 rows=20 width=241) (actual time=5.363..5.366 rows=20 loops=1)
  Buffers: shared hit=1224
  ->  Sort  (cost=2112.04..2113.26 rows=490 width=241) (actual time=5.362..5.363 rows=20 loops=1)
        Sort Key: created_at DESC, id DESC
        Sort Method: top-N heapsort  Memory: 35kB
        Buffers: shared hit=1224
        ->  Seq Scan on jobs_bench  (cost=0.00..2099.00 rows=490 width=241) (actual time=0.008..5.222 rows=490 loops=1)
              Filter: ((created_at < '2026-01-01 13:36:40+00'::timestamp with time zone) AND (tenant_id = 'tenant_5'::text) AND (status = 'completed'::text))
              Rows Removed by Filter: 49510
              Buffers: shared hit=1224
Planning:
  Buffers: shared hit=21
Planning Time: 0.128 ms
Execution Time: 5.387 ms
```

### After `CREATE INDEX (tenant_id, status, created_at DESC, id DESC)`
```text
Limit  (cost=0.41..68.22 rows=20 width=240) (actual time=0.040..0.092 rows=20 loops=1)
  Buffers: shared hit=20 read=4
  ->  Index Scan using idx_jobs_bench_tenant_status_created on jobs_bench  (cost=0.41..1678.48 rows=495 width=240) (actual time=0.038..0.089 rows=20 loops=1)
        Index Cond: ((tenant_id = 'tenant_5'::text) AND (status = 'completed'::text) AND (created_at < '2026-01-01 13:36:40+00'::timestamp with time zone))
        Buffers: shared hit=20 read=4
Planning Time: 0.061 ms
Execution Time: 0.104 ms
```
