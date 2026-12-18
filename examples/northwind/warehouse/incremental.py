"""Watermarks and late-arriving fact rows.

The watermark comparison is exclusive (``>``). A row timestamp equal to the
stored watermark has already been loaded and must not load again.
"""

from __future__ import annotations

import json
from typing import Any

import duckdb

from warehouse.dims import lookup_as_of
from warehouse.sqlutil import table_exists

# Specs and tests depend on this operator. The mock's first attempt for the
# incremental spec replaces it with ">=" so the exclusive-watermark test fails.
WATERMARK_OP = ">"


def ensure_watermark(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS load_watermark (
            source VARCHAR,
            watermark VARCHAR,
            batch_id VARCHAR
        )
        """
    )


def ensure_late(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS late_arriving (
            record_key VARCHAR,
            source VARCHAR,
            payload VARCHAR,
            reason VARCHAR,
            batch_id VARCHAR,
            status VARCHAR
        )
        """
    )


def get_watermark(con: duckdb.DuckDBPyConnection, source: str) -> str | None:
    ensure_watermark(con)
    if not table_exists(con, "load_watermark"):
        return None
    row = con.execute(
        "SELECT watermark FROM load_watermark WHERE source = ?",
        [source],
    ).fetchone()
    return None if row is None else str(row[0])


def advance_watermark(
    con: duckdb.DuckDBPyConnection,
    source: str,
    candidate: str | None,
    batch_id: str,
) -> str | None:
    """Move the watermark forward. Never move it backward."""
    ensure_watermark(con)
    current = get_watermark(con, source)
    if candidate is None:
        return current
    if current is not None and candidate <= current:
        return current
    con.execute("DELETE FROM load_watermark WHERE source = ?", [source])
    con.execute(
        "INSERT INTO load_watermark VALUES (?, ?, ?)",
        [source, candidate, batch_id],
    )
    return candidate


def is_after_watermark(value: str, watermark: str | None) -> bool:
    """Return True when ``value`` should be loaded given the stored watermark."""
    if watermark is None:
        return True
    left = str(value)
    right = str(watermark)
    if WATERMARK_OP == ">":
        return left > right
    if WATERMARK_OP == ">=":
        return left >= right
    raise ValueError(f"unsupported watermark operator: {WATERMARK_OP}")


def park_late(
    con: duckdb.DuckDBPyConnection,
    *,
    record_key: str,
    source: str,
    payload: dict[str, Any],
    reason: str,
    batch_id: str,
) -> None:
    ensure_late(con)
    con.execute(
        "DELETE FROM late_arriving WHERE record_key = ? AND source = ? AND status = 'open'",
        [record_key, source],
    )
    con.execute(
        """
        INSERT INTO late_arriving
        VALUES (?, ?, ?, ?, ?, 'open')
        """,
        [record_key, source, json.dumps(payload), reason, batch_id],
    )


def resolve_late_premiums(con: duckdb.DuckDBPyConnection, batch_id: str) -> int:
    """Load parked premiums once their policy version exists. Safe to re-run."""
    from warehouse.facts import insert_premium

    ensure_late(con)
    rows = con.execute(
        """
        SELECT record_key, payload
        FROM late_arriving
        WHERE source = 'premium' AND status = 'open'
        """
    ).fetchall()
    resolved = 0
    for record_key, payload_text in rows:
        payload = json.loads(payload_text)
        found = lookup_as_of(
            con,
            "dim_policy",
            "policy_id",
            payload["policy_id"],
            payload["posted_at"],
            ["policy_sk", "policyholder_id", "product_code", "broker_id"],
        )
        if found is None:
            continue
        insert_premium(con, payload, found, batch_id)
        con.execute(
            """
            UPDATE late_arriving
            SET status = 'resolved', batch_id = ?
            WHERE record_key = ? AND source = 'premium' AND status = 'open'
            """,
            [batch_id, record_key],
        )
        resolved += 1
    return resolved
