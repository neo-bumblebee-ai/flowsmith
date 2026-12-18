FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    "duckdb>=1.1" \
    "pyyaml>=6" \
    "confluent-kafka>=2.6" \
    "psycopg[binary]>=3.2"

COPY examples/northwind /app

ENV PYTHONPATH=/app \
    BROKER=kafka \
    PYTHONDONTWRITEBYTECODE=1

CMD ["python", "-m", "warehouse.streaming", "consume", "--wait-seconds", "30"]
