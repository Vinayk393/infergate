import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://infergate:infergate@postgres:5432/infergate"
    )
    sqs_endpoint_url: str = os.getenv("SQS_ENDPOINT_URL", "")
    sqs_queue_name: str = os.getenv("SQS_QUEUE_NAME", "infergate-jobs")
    sqs_dlq_name: str = os.getenv("SQS_DLQ_NAME", "infergate-jobs-dlq")
    aws_region: str = os.getenv("AWS_REGION", "us-east-1")
    upstream_url: str = os.getenv("UPSTREAM_URL", "http://upstream-mock:8001").rstrip("/")
    upstream_timeout_ms: int = int(os.getenv("UPSTREAM_TIMEOUT_MS", "2000"))
    worker_concurrency: int = int(os.getenv("WORKER_CONCURRENCY", "8"))
    max_attempts: int = int(os.getenv("MAX_ATTEMPTS", "3"))
    base_backoff_sec: float = float(os.getenv("BASE_BACKOFF_SEC", "0.25"))
    visibility_timeout_sec: int = int(os.getenv("VISIBILITY_TIMEOUT_SEC", "10"))
    stale_running_sec: int = int(os.getenv("STALE_RUNNING_SEC", "8"))
    otel_endpoint: str = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL", "postgresql://infergate:infergate@postgres:5432/infergate"
        ),
        sqs_endpoint_url=os.getenv("SQS_ENDPOINT_URL", ""),
        sqs_queue_name=os.getenv("SQS_QUEUE_NAME", "infergate-jobs"),
        sqs_dlq_name=os.getenv("SQS_DLQ_NAME", "infergate-jobs-dlq"),
        aws_region=os.getenv("AWS_REGION", "us-east-1"),
        upstream_url=os.getenv("UPSTREAM_URL", "http://upstream-mock:8001").rstrip("/"),
        upstream_timeout_ms=int(os.getenv("UPSTREAM_TIMEOUT_MS", "2000")),
        worker_concurrency=int(os.getenv("WORKER_CONCURRENCY", "8")),
        max_attempts=int(os.getenv("MAX_ATTEMPTS", "3")),
        base_backoff_sec=float(os.getenv("BASE_BACKOFF_SEC", "0.25")),
        visibility_timeout_sec=int(os.getenv("VISIBILITY_TIMEOUT_SEC", "10")),
        stale_running_sec=int(os.getenv("STALE_RUNNING_SEC", "8")),
        otel_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
    )
