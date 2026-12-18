"""Transactional facts: premium postings and claim movements, with surrogate lookups."""

from __future__ import annotations

from typing import Any

import duckdb

from warehouse.dims import lookup_as_of
from warehouse.incremental import is_after_watermark, park_late
from warehouse.quarantine import Reject, quarantine
from warehouse.sqlutil import ident


def ensure_fact_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_premium (
            premium_id VARCHAR,
            policy_id VARCHAR,
            policy_sk BIGINT,
            policyholder_sk BIGINT,
            policyholder_country VARCHAR,
            product_code VARCHAR,
            broker_id VARCHAR,
            currency_code VARCHAR,
            posted_at TIMESTAMP,
            date_key DATE,
            written_amount DOUBLE,
            earned_amount DOUBLE,
            batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_claim (
            claim_txn_id VARCHAR,
            claim_id VARCHAR,
            policy_id VARCHAR,
            policy_sk BIGINT,
            txn_type VARCHAR,
            amount DOUBLE,
            txn_at TIMESTAMP,
            date_key DATE,
            batch_id VARCHAR
        )
        """
    )


def insert_premium(
    con: duckdb.DuckDBPyConnection,
    payload: dict[str, Any],
    policy_version: tuple,
    batch_id: str,
) -> None:
    """Upsert one premium by business key. Re-running replaces the same key."""
    ensure_fact_tables(con)
    policy_sk, policyholder_id, product_code, broker_id = policy_version
    holder = lookup_as_of(
        con,
        "dim_policyholder",
        "policyholder_id",
        policyholder_id,
        str(payload["posted_at"]),
        ["policyholder_sk", "country_code"],
    )
    if holder is None:
        raise ValueError(f"policyholder {policyholder_id} has no version at {payload['posted_at']}")
    posted = str(payload["posted_at"])
    con.execute("DELETE FROM fact_premium WHERE premium_id = ?", [payload["premium_id"]])
    con.execute(
        """
        INSERT INTO fact_premium VALUES (?, ?, ?, ?, ?, ?, ?, ?, CAST(? AS TIMESTAMP), CAST(? AS DATE), ?, ?, ?)
        """,
        [
            payload["premium_id"],
            payload["policy_id"],
            policy_sk,
            holder[0],
            holder[1],
            product_code,
            broker_id,
            payload["currency_code"],
            posted,
            posted,
            float(payload["written_amount"]),
            float(payload["earned_amount"]),
            batch_id,
        ],
    )


def load_premiums(
    con: duckdb.DuckDBPyConnection,
    batch_id: str,
    *,
    source_table: str = "stg_premiums",
    strict_fk: bool = False,
    watermark: str | None = None,
) -> dict[str, int | str | None]:
    """Load premiums. Bad amounts are rejected. Unknown policies are late, or rejected when strict."""
    ensure_fact_tables(con)
    table = ident(source_table)
    rows = con.execute(
        f"""
        SELECT premium_id, policy_id, posted_at, written_amount, earned_amount, currency_code
        FROM {table}
        """
    ).fetchall()
    loaded = rejected = late = 0
    max_loaded: str | None = None
    for premium_id, policy_id, posted_at, written, earned, currency in rows:
        posted = str(posted_at)
        if not is_after_watermark(posted, watermark):
            continue
        payload = {
            "premium_id": premium_id,
            "policy_id": policy_id,
            "posted_at": posted,
            "written_amount": written,
            "earned_amount": earned,
            "currency_code": currency,
        }
        if float(written) < 0 or float(earned) < 0:
            quarantine(
                con,
                Reject(
                    record_key=premium_id,
                    rule_id="premium_amount_non_negative",
                    reason="written_amount and earned_amount must be >= 0",
                    source="premiums",
                    batch_id=batch_id,
                    payload={key: str(value) for key, value in payload.items()},
                ),
            )
            rejected += 1
            continue
        found = lookup_as_of(
            con,
            "dim_policy",
            "policy_id",
            policy_id,
            posted,
            ["policy_sk", "policyholder_id", "product_code", "broker_id"],
        )
        if found is None:
            if strict_fk:
                quarantine(
                    con,
                    Reject(
                        record_key=premium_id,
                        rule_id="premium_policy_fk",
                        reason=f"policy_id {policy_id} is not in dim_policy",
                        source="premiums",
                        batch_id=batch_id,
                        payload={key: str(value) for key, value in payload.items()},
                    ),
                )
                rejected += 1
            else:
                park_late(
                    con,
                    record_key=premium_id,
                    source="premium",
                    payload=payload,
                    reason=f"policy_id {policy_id} is not effective yet",
                    batch_id=batch_id,
                )
                late += 1
            continue
        insert_premium(con, payload, found, batch_id)
        loaded += 1
        if max_loaded is None or posted > max_loaded:
            max_loaded = posted
    return {"loaded": loaded, "rejected": rejected, "late": late, "max_posted_at": max_loaded}


def load_claims(con: duckdb.DuckDBPyConnection, batch_id: str) -> int:
    """Load claim movements. The grain is one row per claim transaction."""
    ensure_fact_tables(con)
    rows = con.execute(
        """
        SELECT claim_txn_id, claim_id, policy_id, txn_type, amount, txn_at
        FROM stg_claims
        """
    ).fetchall()
    loaded = 0
    allowed = {"reported", "paid", "reserve", "closed"}
    for claim_txn_id, claim_id, policy_id, txn_type, amount, txn_at in rows:
        when = str(txn_at)
        if txn_type not in allowed:
            quarantine(
                con,
                Reject(
                    record_key=claim_txn_id,
                    rule_id="claim_type_allowed",
                    reason=f"txn_type {txn_type} is not allowed",
                    source="claims",
                    batch_id=batch_id,
                    payload={"claim_txn_id": claim_txn_id},
                ),
            )
            continue
        found = lookup_as_of(
            con,
            "dim_policy",
            "policy_id",
            policy_id,
            when,
            ["policy_sk"],
        )
        if found is None:
            quarantine(
                con,
                Reject(
                    record_key=claim_txn_id,
                    rule_id="claim_policy_fk",
                    reason=f"policy_id {policy_id} is not in dim_policy",
                    source="claims",
                    batch_id=batch_id,
                    payload={"claim_txn_id": claim_txn_id, "policy_id": policy_id},
                ),
            )
            continue
        con.execute("DELETE FROM fact_claim WHERE claim_txn_id = ?", [claim_txn_id])
        con.execute(
            """
            INSERT INTO fact_claim VALUES (?, ?, ?, ?, ?, ?, CAST(? AS TIMESTAMP), CAST(? AS DATE), ?)
            """,
            [claim_txn_id, claim_id, policy_id, found[0], txn_type, float(amount), when, when, batch_id],
        )
        loaded += 1
    return loaded
