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

Publish these seven synthetic events, in order. Each event is a dict with the keys shown, spelled as shown. The YAML event rules check these keys. `publish_demo` returns 7.

1. `event_id` E1, `type` credit_decision, `decision_id` CD100, `buyer_id` BY001, `country_code` GB, `industry` timber, `decision_type` increase, `requested_amount` 180000, `approved_amount` 150000.
2. `event_id` E2, `type` credit_decision, `decision_id` CD101, `buyer_id` BY004, `country_code` US, `industry` agriculture, `decision_type` cancel, `requested_amount` 20000, `approved_amount` 0.
3. `event_id` E3, `type` exposure, `buyer_id` BY001, `country_code` GB, `industry` timber, `approved_limit` 150000, `utilized_amount` 90000, `over_limit_flag` false.
4. `event_id` E4, `type` exposure, `buyer_id` BY009, `country_code` FR, `industry` ceramics, `approved_limit` 100, `utilized_amount` 500, `over_limit_flag` false. This row is over the limit and is the dead letter.
5. `event_id` E5, `type` claim_notification, `claim_id` CLM900, `notified_on` 2024-08-01.
6. `event_id` E6, `type` premium_posting, `premium_id` PRM900, `policy_id` POL001, `written_amount` 1000.
7. `event_id` E7, `type` risk_grade_change, `buyer_id` BY001, `risk_grade` BBB.

## Consumer

- Apply the YAML event rules. The over-limit exposure goes to the dead-letter topic and to `error_reject`. The other events upsert into the serving store.
- Checkpoint the offset and the processed event ids. A second consume does not change claim counts, approval counts, or error counts.
- Serving reads: utilization by buyer, an approval rate, claims notified on a given date, and the latest risk grade. An over-limit exposure is not stored as a serving row. It is a dead letter and an `error_reject` row.
- `approval_rate()`: `decisions` is the number of stored credit decisions. `rate` is the share of them that are approved: `decision_type` is not cancel and `approved_amount` is above zero. After the demo that is 2 decisions and a rate of 0.5.
- `utilization()`: the last value in each row is utilized amount divided by approved limit, as a fraction. BY001 is 0.6. It is null when the limit is zero.
- `over_limit_alerts()`: the stored exposure rows whose utilized amount is above the approved limit, as buyer id, approved limit, utilized amount. Such a row is stored only when its `over_limit_flag` is true. After the demo the list is empty, because E4 was never stored.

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
