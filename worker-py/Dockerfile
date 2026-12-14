FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini .
COPY alembic ./alembic
COPY infergate_worker ./infergate_worker
COPY scripts ./scripts

ENV PYTHONPATH=/app

CMD ["python3", "-m", "infergate_worker.cli", "run-worker"]
