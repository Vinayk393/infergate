"""Create jobs table with idempotency and pagination indexes

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id UUID PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'dead_lettered')),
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
    op.execute(
        """
        ALTER TABLE jobs
        ADD CONSTRAINT uq_jobs_tenant_idempotency
        UNIQUE (tenant_id, idempotency_key);
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jobs_tenant_status_created
        ON jobs (tenant_id, status, created_at DESC);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_jobs_tenant_status_created;")
    op.execute("DROP TABLE IF EXISTS jobs;")
