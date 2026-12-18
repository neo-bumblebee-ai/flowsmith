"""Synthetic event stream with an in-memory broker and a restart-safe consumer.

The Kafka and Postgres adapters are optional. Tests and CI use the in-memory
broker and a DuckDB serving store. ``make demo`` points the same functions at
Redpanda and Postgres.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol

import duckdb

from warehouse.quality import event_rules, load_rules, validate_row

EVENTS_TOPIC = "northwind.events"
DLQ_TOPIC = "northwind.dlq"


class Broker(Protocol):
    def publish(self, topic: str, event: dict[str, Any]) -> int: ...

    def read_from(self, topic: str, offset: int) -> list[tuple[int, dict[str, Any]]]: ...


class FakeBroker:
    """A tiny topic log. Offsets are list indexes, which is enough for tests."""

    def __init__(self) -> None:
        self.topics: dict[str, list[dict[str, Any]]] = {}

    def publish(self, topic: str, event: dict[str, Any]) -> int:
        bucket = self.topics.setdefault(topic, [])
        bucket.append(event)
        return len(bucket) - 1

    def read_from(self, topic: str, offset: int) -> list[tuple[int, dict[str, Any]]]:
        rows = self.topics.get(topic, [])
        return [(index, rows[index]) for index in range(offset, len(rows))]


class Checkpoint:
    """Consumer offset plus processed event ids, so a replay does not double-apply."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.offset = 0
        self.processed_ids: set[str] = set()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.offset = int(data["offset"])
            self.processed_ids = set(data["processed_ids"])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"offset": self.offset, "processed_ids": sorted(self.processed_ids)}),
            encoding="utf-8",
        )


class ServingStore:
    """Near-real-time aggregates. DuckDB is the default; Postgres is optional."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(db_path))
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS serve_decision (
                decision_id VARCHAR,
                buyer_id VARCHAR,
                country_code VARCHAR,
                industry VARCHAR,
                decision_type VARCHAR,
                requested_amount DOUBLE,
                approved_amount DOUBLE,
                approved BOOLEAN
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS serve_exposure (
                buyer_id VARCHAR,
                country_code VARCHAR,
                industry VARCHAR,
                approved_limit DOUBLE,
                utilized_amount DOUBLE
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS serve_claim (
                claim_id VARCHAR,
                notified_on DATE
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS serve_premium (
                premium_id VARCHAR,
                policy_id VARCHAR,
                written_amount DOUBLE
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS serve_buyer_grade (
                buyer_id VARCHAR,
                risk_grade VARCHAR
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS error_reject (
                batch_id VARCHAR,
                source VARCHAR,
                rule_id VARCHAR,
                reason VARCHAR,
                record_key VARCHAR,
                payload VARCHAR,
                status VARCHAR,
                resolution_batch_id VARCHAR
            )
            """
        )

    def close(self) -> None:
        self.con.close()

    def _replace(self, table: str, key: str, key_value: str, columns: list[str], values: list[Any]) -> None:
        self.con.execute(f"DELETE FROM {table} WHERE {key} = ?", [key_value])
        marks = ", ".join("?" for _ in columns)
        names = ", ".join(columns)
        self.con.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", values)

    def upsert_decision(self, event: dict[str, Any]) -> None:
        approved = event["decision_type"] != "cancel" and float(event["approved_amount"]) > 0
        self._replace(
            "serve_decision",
            "decision_id",
            event["decision_id"],
            [
                "decision_id",
                "buyer_id",
                "country_code",
                "industry",
                "decision_type",
                "requested_amount",
                "approved_amount",
                "approved",
            ],
            [
                event["decision_id"],
                event["buyer_id"],
                event.get("country_code"),
                event.get("industry"),
                event["decision_type"],
                float(event["requested_amount"]),
                float(event["approved_amount"]),
                approved,
            ],
        )

    def upsert_exposure(self, event: dict[str, Any]) -> None:
        self._replace(
            "serve_exposure",
            "buyer_id",
            event["buyer_id"],
            ["buyer_id", "country_code", "industry", "approved_limit", "utilized_amount"],
            [
                event["buyer_id"],
                event.get("country_code"),
                event.get("industry"),
                float(event["approved_limit"]),
                float(event["utilized_amount"]),
            ],
        )

    def upsert_claim(self, event: dict[str, Any]) -> None:
        self._replace(
            "serve_claim",
            "claim_id",
            event["claim_id"],
            ["claim_id", "notified_on"],
            [event["claim_id"], event["notified_on"]],
        )

    def upsert_premium(self, event: dict[str, Any]) -> None:
        self._replace(
            "serve_premium",
            "premium_id",
            event["premium_id"],
            ["premium_id", "policy_id", "written_amount"],
            [event["premium_id"], event["policy_id"], float(event["written_amount"])],
        )

    def upsert_grade(self, event: dict[str, Any]) -> None:
        self._replace(
            "serve_buyer_grade",
            "buyer_id",
            event["buyer_id"],
            ["buyer_id", "risk_grade"],
            [event["buyer_id"], event["risk_grade"]],
        )

    def record_error(self, event: dict[str, Any], rule_id: str, reason: str) -> None:
        self.con.execute(
            """
            INSERT INTO error_reject
            VALUES ('stream', ?, ?, ?, ?, ?, 'open', NULL)
            """,
            [
                event.get("type", "event"),
                rule_id,
                reason,
                event.get("event_id"),
                json.dumps(event),
            ],
        )

    def utilization(self) -> list[tuple]:
        return self.con.execute(
            """
            SELECT
                buyer_id,
                country_code,
                industry,
                approved_limit,
                utilized_amount,
                CASE
                    WHEN approved_limit = 0 THEN NULL
                    ELSE utilized_amount / approved_limit
                END AS utilization_pct
            FROM serve_exposure
            ORDER BY buyer_id
            """
        ).fetchall()

    def approval_rate(self) -> dict[str, float]:
        row = self.con.execute(
            """
            SELECT
                COALESCE(AVG(CASE WHEN approved THEN 1.0 ELSE 0.0 END), 0),
                COUNT(*)
            FROM serve_decision
            """
        ).fetchone()
        return {"rate": float(row[0]) if row else 0.0, "decisions": float(row[1]) if row else 0.0}

    def claims_on(self, day: str) -> int:
        row = self.con.execute(
            "SELECT COUNT(*) FROM serve_claim WHERE notified_on = CAST(? AS DATE)",
            [day],
        ).fetchone()
        return int(row[0]) if row else 0

    def over_limit_alerts(self) -> list[tuple]:
        return self.con.execute(
            """
            SELECT buyer_id, approved_limit, utilized_amount
            FROM serve_exposure
            WHERE utilized_amount > approved_limit
            ORDER BY buyer_id
            """
        ).fetchall()


def demo_events() -> list[dict[str, Any]]:
    """A short synthetic stream. One exposure event is intentionally over limit."""
    return [
        {
            "event_id": "E1",
            "type": "credit_decision",
            "decision_id": "CD100",
            "buyer_id": "BY001",
            "country_code": "GB",
            "industry": "timber",
            "decision_type": "increase",
            "requested_amount": 180000,
            "approved_amount": 150000,
        },
        {
            "event_id": "E2",
            "type": "credit_decision",
            "decision_id": "CD101",
            "buyer_id": "BY004",
            "country_code": "US",
            "industry": "agriculture",
            "decision_type": "cancel",
            "requested_amount": 20000,
            "approved_amount": 0,
        },
        {
            "event_id": "E3",
            "type": "exposure",
            "buyer_id": "BY001",
            "country_code": "GB",
            "industry": "timber",
            "approved_limit": 150000,
            "utilized_amount": 90000,
            "over_limit_flag": False,
        },
        {
            "event_id": "E4",
            "type": "exposure",
            "buyer_id": "BY009",
            "country_code": "FR",
            "industry": "ceramics",
            "approved_limit": 100,
            "utilized_amount": 500,
            "over_limit_flag": False,
        },
        {
            "event_id": "E5",
            "type": "claim_notification",
            "claim_id": "CLM900",
            "notified_on": "2024-08-01",
        },
        {
            "event_id": "E6",
            "type": "premium_posting",
            "premium_id": "PRM900",
            "policy_id": "POL001",
            "written_amount": 1000,
        },
        {
            "event_id": "E7",
            "type": "risk_grade_change",
            "buyer_id": "BY001",
            "risk_grade": "BBB",
        },
    ]


def apply_event(store: ServingStore, event: dict[str, Any]) -> None:
    kind = event["type"]
    if kind == "credit_decision":
        store.upsert_decision(event)
    elif kind == "exposure":
        store.upsert_exposure(event)
    elif kind == "claim_notification":
        store.upsert_claim(event)
    elif kind == "premium_posting":
        store.upsert_premium(event)
    elif kind == "risk_grade_change":
        store.upsert_grade(event)
    else:
        raise ValueError(f"unknown event type: {kind}")


def consume_available(
    broker: Broker,
    store: ServingStore,
    checkpoint: Checkpoint,
    rules: dict[str, Any],
    *,
    topic: str = EVENTS_TOPIC,
    dlq: str = DLQ_TOPIC,
) -> int:
    """Apply new events once. Bad events go to the dead-letter topic and error_reject."""
    handled = 0
    for offset, event in broker.read_from(topic, checkpoint.offset):
        event_id = str(event["event_id"])
        if event_id in checkpoint.processed_ids:
            checkpoint.offset = offset + 1
            continue
        problems = validate_row(event, event_rules(rules, event["type"]))
        if problems:
            broker.publish(dlq, {"event": event, "problems": problems})
            for rule_id, reason in problems:
                store.record_error(event, rule_id, reason)
        else:
            apply_event(store, event)
        checkpoint.processed_ids.add(event_id)
        checkpoint.offset = offset + 1
        handled += 1
    checkpoint.save()
    return handled


def publish_demo(broker: Broker, topic: str = EVENTS_TOPIC) -> int:
    for event in demo_events():
        broker.publish(topic, event)
    return len(demo_events())


def broker_from_env() -> Broker:
    kind = os.environ.get("BROKER", "memory")
    if kind == "memory":
        return FakeBroker()
    if kind == "kafka":
        from warehouse.kafka_io import KafkaBroker

        return KafkaBroker(os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:19092"))
    raise ValueError(f"unknown BROKER value: {kind}")


def _open_store(path: Path) -> ServingStore:
    dsn = os.environ.get("SERVING_DSN")
    if not dsn:
        return ServingStore(path)
    from warehouse.serving_postgres import PostgresServing

    return PostgresServing(dsn)  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Northwind Assurance stream demo")
    parser.add_argument("command", choices=["produce", "consume", "demo"])
    parser.add_argument("--rules", type=Path, default=Path("dq/rules.yaml"))
    parser.add_argument("--checkpoint", type=Path, default=Path("checkpoints/stream.json"))
    parser.add_argument("--serving", type=Path, default=Path("serving.duckdb"))
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=0,
        help="Keep polling the broker. The Docker demo uses this so the consumer outlives the producer.",
    )
    args = parser.parse_args(argv)
    if args.command == "produce":
        broker = broker_from_env()
        count = publish_demo(broker)
        print(f"published {count} events")
        return
    rules = load_rules(args.rules)
    store = _open_store(args.serving)
    try:
        if args.command == "demo":
            broker: Broker = FakeBroker()
            publish_demo(broker)
        else:
            broker = broker_from_env()
        deadline = time.time() + max(args.wait_seconds, 0)
        handled = 0
        while True:
            handled += consume_available(broker, store, Checkpoint(args.checkpoint), rules)
            if time.time() >= deadline:
                break
            time.sleep(1)
        print(f"consumed {handled} events")
    finally:
        store.close()


if __name__ == "__main__":
    main()
