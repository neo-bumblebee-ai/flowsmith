"""Optional Postgres serving store for the live demo.

The DuckDB ``ServingStore`` is what tests run. This module is imported only
when ``SERVING_DSN`` is set.
"""

from __future__ import annotations

import json
import os
from typing import Any


def postgres_dsn() -> str | None:
    return os.environ.get("SERVING_DSN")


def connect_postgres(dsn: str | None = None):
    """Open a psycopg connection. Raises a clear error when the extra is missing."""
    target = dsn or postgres_dsn()
    if not target:
        raise RuntimeError("SERVING_DSN is not set")
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("psycopg is not installed. Install the stream extra: uv sync --extra stream") from exc
    return psycopg.connect(target)


class PostgresServing:
    """Same upserts as the DuckDB store, for the Docker demo."""

    def __init__(self, dsn: str) -> None:
        self.con = connect_postgres(dsn)
        self._prepare()

    def _prepare(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS serve_decision (
                decision_id TEXT PRIMARY KEY,
                buyer_id TEXT,
                country_code TEXT,
                industry TEXT,
                decision_type TEXT,
                requested_amount DOUBLE PRECISION,
                approved_amount DOUBLE PRECISION,
                approved BOOLEAN
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS serve_exposure (
                buyer_id TEXT PRIMARY KEY,
                country_code TEXT,
                industry TEXT,
                approved_limit DOUBLE PRECISION,
                utilized_amount DOUBLE PRECISION
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS serve_claim (
                claim_id TEXT PRIMARY KEY,
                notified_on DATE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS serve_premium (
                premium_id TEXT PRIMARY KEY,
                policy_id TEXT,
                written_amount DOUBLE PRECISION
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS serve_buyer_grade (
                buyer_id TEXT PRIMARY KEY,
                risk_grade TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS error_reject (
                batch_id TEXT,
                source TEXT,
                rule_id TEXT,
                reason TEXT,
                record_key TEXT,
                payload TEXT,
                status TEXT,
                resolution_batch_id TEXT
            )
            """,
        ]
        with self.con.cursor() as cur:
            for statement in statements:
                cur.execute(statement)
        self.con.commit()

    def _upsert(self, sql: str, params: list[Any]) -> None:
        with self.con.cursor() as cur:
            cur.execute(sql, params)
        self.con.commit()

    def upsert_decision(self, event: dict[str, Any]) -> None:
        approved = event["decision_type"] != "cancel" and float(event["approved_amount"]) > 0
        self._upsert(
            """
            INSERT INTO serve_decision VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (decision_id) DO UPDATE SET
                buyer_id = EXCLUDED.buyer_id,
                country_code = EXCLUDED.country_code,
                industry = EXCLUDED.industry,
                decision_type = EXCLUDED.decision_type,
                requested_amount = EXCLUDED.requested_amount,
                approved_amount = EXCLUDED.approved_amount,
                approved = EXCLUDED.approved
            """,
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
        self._upsert(
            """
            INSERT INTO serve_exposure VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (buyer_id) DO UPDATE SET
                country_code = EXCLUDED.country_code,
                industry = EXCLUDED.industry,
                approved_limit = EXCLUDED.approved_limit,
                utilized_amount = EXCLUDED.utilized_amount
            """,
            [
                event["buyer_id"],
                event.get("country_code"),
                event.get("industry"),
                float(event["approved_limit"]),
                float(event["utilized_amount"]),
            ],
        )

    def upsert_claim(self, event: dict[str, Any]) -> None:
        self._upsert(
            """
            INSERT INTO serve_claim VALUES (%s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET notified_on = EXCLUDED.notified_on
            """,
            [event["claim_id"], event["notified_on"]],
        )

    def upsert_premium(self, event: dict[str, Any]) -> None:
        self._upsert(
            """
            INSERT INTO serve_premium VALUES (%s, %s, %s)
            ON CONFLICT (premium_id) DO UPDATE SET
                policy_id = EXCLUDED.policy_id,
                written_amount = EXCLUDED.written_amount
            """,
            [event["premium_id"], event["policy_id"], float(event["written_amount"])],
        )

    def upsert_grade(self, event: dict[str, Any]) -> None:
        self._upsert(
            """
            INSERT INTO serve_buyer_grade VALUES (%s, %s)
            ON CONFLICT (buyer_id) DO UPDATE SET risk_grade = EXCLUDED.risk_grade
            """,
            [event["buyer_id"], event["risk_grade"]],
        )

    def record_error(self, event: dict[str, Any], rule_id: str, reason: str) -> None:
        # A restarted consumer replays the stream, so a reject replaces its earlier copy.
        self._upsert(
            "DELETE FROM error_reject WHERE batch_id = 'stream' AND record_key = %s AND rule_id = %s",
            [event.get("event_id"), rule_id],
        )
        self._upsert(
            """
            INSERT INTO error_reject VALUES ('stream', %s, %s, %s, %s, %s, 'open', NULL)
            """,
            [
                event.get("type", "event"),
                rule_id,
                reason,
                event.get("event_id"),
                json.dumps(event),
            ],
        )

    def close(self) -> None:
        self.con.close()
