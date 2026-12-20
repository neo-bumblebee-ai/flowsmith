---
id: streaming_serving
title: In-memory stream, dead letters, and serving aggregates
skills:
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/credit_decisions.csv')
---

# Streaming serving path

Add a synthetic producer and a consumer in `warehouse/streaming.py`. Tests use an in-memory broker. Kafka and Postgres adapters stay optional and are not imported during tests.

## Events

Publish these seven synthetic events, in order. Each object has `event_id` and `type`. `publish_demo` returns 7.

1. `credit_decision` E1, buyer BY001, country GB, industry timber, decision increase, requested 180000, approved 150000.
2. `credit_decision` E2, buyer BY004, country US, industry agriculture, decision cancel, requested 20000, approved 0.
3. `exposure` E3, buyer BY001, country GB, industry timber, approved_limit 150000, utilized_amount 90000, over_limit_flag false.
4. `exposure` E4, buyer BY009, country FR, industry ceramics, approved_limit 100, utilized_amount 500, over_limit_flag false. This row is over the limit and is the dead letter.
5. `claim_notification` E5, claim CLM900, notified_on 2024-08-01.
6. `premium_posting` E6, premium PRM900, policy POL001, written_amount 1000.
7. `risk_grade_change` E7, buyer BY001, risk_grade BBB.

## Consumer

- Apply the YAML event rules. The over-limit exposure goes to the dead-letter topic and to `error_reject`. The other events upsert into the serving store.
- Checkpoint the offset and the processed event ids. A second consume does not change claim counts, approval counts, or error counts.
- Serving reads: utilization by buyer, an approval rate, claims notified on a given date, and the latest risk grade. An over-limit exposure is not stored as a serving row. It is a dead letter and an `error_reject` row.

## Interface contract

Depends on `warehouse.quality.load_rules`. That module and `warehouse/sqlutil.py` are already in the workspace. Do not rewrite them. Tests import only `warehouse/streaming.py`. Also create the optional adapters below so the demo can switch brokers without importing them from the tests.

### warehouse/streaming.py

- `FakeBroker` — in-memory topics. `FakeBroker.publish(topic: str, event: dict) -> int` appends and returns the offset. `FakeBroker.read_from(topic: str, offset: int) -> list[tuple[int, dict]]`.
- `Checkpoint(path: Path)` — load and save JSON with `offset` and `processed_ids`. `Checkpoint.save() -> None`.
- `ServingStore(db_path: Path)` — DuckDB file. `ServingStore.claims_on(day: str) -> int` counts `serve_claim.notified_on`. `ServingStore.approval_rate() -> dict` has keys `rate` and `decisions`. `ServingStore.utilization() -> list[tuple]` rows are buyer id, country, industry, approved limit, utilized amount, utilization percent. `ServingStore.over_limit_alerts() -> list[tuple]`. `ServingStore.close() -> None`. The connection is `ServingStore.con` and can query `error_reject` and `serve_buyer_grade` (`buyer_id`, `risk_grade`).
- `publish_demo(broker, topic: str = "northwind.events") -> int` — publish the synthetic events and return how many were published.
- `consume_available(broker, store, checkpoint, rules, *, topic: str = "northwind.events", dlq: str = "northwind.dlq") -> int` — apply new events, upsert accepted ones, publish failures to the dead-letter topic, insert `error_reject` with `batch_id` `stream`, and save the checkpoint. A second call from the saved checkpoint returns zero.
- Table names: only `serve_claim` and `serve_buyer_grade` are fixed. Name the other serving tables yourself, starting with `serve_`.

### warehouse/kafka_io.py

- `KafkaBroker(bootstrap: str)` — optional Redpanda client. `KafkaBroker.publish(topic: str, event: dict) -> int`. `KafkaBroker.read_from(topic: str, offset: int) -> list[tuple[int, dict]]`. Import `confluent_kafka` only inside the class, and raise `RuntimeError` if it is missing.

### warehouse/serving_postgres.py

- `postgres_dsn() -> str | None` — `SERVING_DSN` from the environment.
- `connect_postgres(dsn: str | None = None)` — open psycopg, or raise `RuntimeError` if the driver or DSN is missing.
- `PostgresServing(dsn: str)` — same upsert methods as `ServingStore` (`upsert_decision`, `upsert_exposure`, `upsert_claim`, `upsert_premium`, `upsert_grade`, `record_error`, `close`) against Postgres. Import psycopg only when constructing the store.
