"""Set-based versions of the four row-at-a-time loaders, for the one-time history load.

The loaders in ``warehouse.facts`` and ``warehouse.snapshots`` read a feed and handle one row
at a time: look up the policy, check the row, insert it. That is easy to read and easy to test,
and it is slow. These functions do the same work with one join per feed.

They must give the same tables as the row loaders, so they share their rules:

- A row is matched to the dimension version in effect on the row's own date.
- A good row replaces any earlier row with the same business key. In one feed, the last wins.
- Good rows are written in feed order, so later sums over the facts add up in the same order.
- A bad row is never loaded. It is handed to the same ``quarantine`` and ``park_late``
  functions the row loaders call, in feed order. Bad rows are few, so that part stays a loop.
"""

from __future__ import annotations

import duckdb
from warehouse.facts import ensure_fact_tables
from warehouse.incremental import WATERMARK_OP, park_late
from warehouse.quarantine import Reject, quarantine
from warehouse.snapshots import ensure_snapshot_tables
from warehouse.sqlutil import ident

CLAIM_TYPES = ("reported", "paid", "reserve", "closed")
_BLANKS = "' ' || chr(9) || chr(10) || chr(13)"


def _as_of(alias: str, table: str, key: str, source_key: str, when: str) -> str:
    """A join to the one version of ``table`` in effect at ``when``."""
    return (
        f"LEFT JOIN {table} {alias} ON {alias}.{key} = {source_key} "
        f"AND CAST({when} AS TIMESTAMP) >= {alias}.effective_from "
        f"AND ({alias}.effective_to IS NULL OR CAST({when} AS TIMESTAMP) < {alias}.effective_to)"
    )


def _require(con: duckdb.DuckDBPyConnection, table: str, columns: list[str], where: str = "true") -> None:
    """Stop the load when a number is missing. The row loaders stop on the same rows."""
    missing = " OR ".join(f"{column} IS NULL" for column in columns)
    count = con.execute(f"SELECT COUNT(*) FROM {table} WHERE ({where}) AND ({missing})").fetchone()[0]
    if count:
        raise ValueError(f"{count} row(s) have no value in {' or '.join(columns)}")


def _resolve(con: duckdb.DuckDBPyConnection, name: str, sql: str, params: list | None = None) -> None:
    """Materialise a feed joined to its dimensions, one row per feed row, numbered in feed order."""
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS {sql}", params or [])


def load_premiums(
    con: duckdb.DuckDBPyConnection,
    batch_id: str,
    *,
    source_table: str = "stg_premiums",
    watermark: str | None = None,
) -> dict[str, int | str | None]:
    """Load premiums in bulk. Bad amounts are rejected and unknown policies are parked as late."""
    ensure_fact_tables(con)
    _resolve(
        con,
        "bulk_premium",
        f"""
        SELECT s.rowid AS rn, s.premium_id, s.policy_id, s.posted_at, s.written_amount, s.earned_amount,
               s.currency_code, p.policy_sk, p.policyholder_id, p.product_code, p.broker_id,
               h.policyholder_sk, h.country_code,
               CAST(s.written_amount AS DOUBLE) < 0 OR CAST(s.earned_amount AS DOUBLE) < 0 AS bad_amount
        FROM {ident(source_table)} s
        {_as_of("p", "dim_policy", "policy_id", "s.policy_id", "s.posted_at")}
        {_as_of("h", "dim_policyholder", "policyholder_id", "p.policyholder_id", "s.posted_at")}
        WHERE CAST(? AS VARCHAR) IS NULL OR s.posted_at {WATERMARK_OP} CAST(? AS VARCHAR)
        QUALIFY ROW_NUMBER() OVER (PARTITION BY s.rowid ORDER BY p.policy_sk, h.policyholder_sk) = 1
        """,
        [watermark, watermark],
    )
    _require(con, "bulk_premium", ["written_amount", "earned_amount"])
    fields = "premium_id, policy_id, posted_at, written_amount, earned_amount, currency_code"
    names = [name.strip() for name in fields.split(",")]
    bad = con.execute(f"SELECT {fields} FROM bulk_premium WHERE bad_amount ORDER BY rn").fetchall()
    for row in bad:
        quarantine(
            con,
            Reject(
                record_key=row[0],
                rule_id="premium_amount_non_negative",
                reason="written_amount and earned_amount must be >= 0",
                source="premiums",
                batch_id=batch_id,
                payload={name: str(value) for name, value in zip(names, row, strict=True)},
            ),
        )
    late = con.execute(
        f"SELECT {fields} FROM bulk_premium WHERE NOT bad_amount AND policy_sk IS NULL ORDER BY rn"
    ).fetchall()
    for row in late:
        park_late(
            con,
            record_key=row[0],
            source="premium",
            payload=dict(zip(names, row, strict=True)),
            reason=f"policy_id {row[1]} is not effective yet",
            batch_id=batch_id,
        )
    good = "NOT bad_amount AND policy_sk IS NOT NULL"
    orphan = con.execute(
        f"SELECT policyholder_id, posted_at FROM bulk_premium "
        f"WHERE {good} AND policyholder_sk IS NULL ORDER BY rn LIMIT 1"
    ).fetchone()
    if orphan is not None:
        raise ValueError(f"policyholder {orphan[0]} has no version at {orphan[1]}")
    con.execute(f"DELETE FROM fact_premium WHERE premium_id IN (SELECT premium_id FROM bulk_premium WHERE {good})")
    con.execute(
        f"""
        INSERT INTO fact_premium
        SELECT premium_id, policy_id, policy_sk, policyholder_sk, country_code, product_code, broker_id,
               currency_code, CAST(posted_at AS TIMESTAMP), CAST(posted_at AS DATE),
               CAST(written_amount AS DOUBLE), CAST(earned_amount AS DOUBLE), ?
        FROM bulk_premium WHERE {good}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY premium_id ORDER BY rn DESC) = 1
        ORDER BY rn
        """,
        [batch_id],
    )
    loaded, newest = con.execute(f"SELECT COUNT(*), MAX(posted_at) FROM bulk_premium WHERE {good}").fetchone()
    con.execute("DROP TABLE bulk_premium")
    return {"loaded": int(loaded), "rejected": len(bad), "late": len(late), "max_posted_at": newest}


def load_claims(con: duckdb.DuckDBPyConnection, batch_id: str) -> int:
    """Load claim movements in bulk. An unknown type or an unknown policy is rejected."""
    ensure_fact_tables(con)
    allowed = ", ".join(f"'{kind}'" for kind in CLAIM_TYPES)
    _resolve(
        con,
        "bulk_claim",
        f"""
        SELECT s.rowid AS rn, s.claim_txn_id, s.claim_id, s.policy_id, s.txn_type, s.amount, s.txn_at,
               p.policy_sk, COALESCE(s.txn_type IN ({allowed}), false) AS known_type
        FROM stg_claims s
        {_as_of("p", "dim_policy", "policy_id", "s.policy_id", "s.txn_at")}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY s.rowid ORDER BY p.policy_sk) = 1
        """,
    )
    bad = con.execute(
        "SELECT claim_txn_id, policy_id, txn_type, known_type FROM bulk_claim "
        "WHERE NOT known_type OR policy_sk IS NULL ORDER BY rn"
    ).fetchall()
    for claim_txn_id, policy_id, txn_type, known_type in bad:
        if not known_type:
            reject = Reject(
                record_key=claim_txn_id,
                rule_id="claim_type_allowed",
                reason=f"txn_type {txn_type} is not allowed",
                source="claims",
                batch_id=batch_id,
                payload={"claim_txn_id": claim_txn_id},
            )
        else:
            reject = Reject(
                record_key=claim_txn_id,
                rule_id="claim_policy_fk",
                reason=f"policy_id {policy_id} is not in dim_policy",
                source="claims",
                batch_id=batch_id,
                payload={"claim_txn_id": claim_txn_id, "policy_id": policy_id},
            )
        quarantine(con, reject)
    good = "known_type AND policy_sk IS NOT NULL"
    _require(con, "bulk_claim", ["amount"], good)
    con.execute(f"DELETE FROM fact_claim WHERE claim_txn_id IN (SELECT claim_txn_id FROM bulk_claim WHERE {good})")
    con.execute(
        f"""
        INSERT INTO fact_claim
        SELECT claim_txn_id, claim_id, policy_id, policy_sk, txn_type, CAST(amount AS DOUBLE),
               CAST(txn_at AS TIMESTAMP), CAST(txn_at AS DATE), ?
        FROM bulk_claim WHERE {good}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY claim_txn_id ORDER BY rn DESC) = 1
        ORDER BY rn
        """,
        [batch_id],
    )
    loaded = con.execute(f"SELECT COUNT(*) FROM bulk_claim WHERE {good}").fetchone()[0]
    con.execute("DROP TABLE bulk_claim")
    return int(loaded)


def load_credit_decisions(con: duckdb.DuckDBPyConnection, batch_id: str) -> int:
    """Load credit decisions in bulk. A buyer or policyholder not on file on the day is rejected."""
    ensure_snapshot_tables(con)
    _resolve(
        con,
        "bulk_decision",
        f"""
        SELECT s.rowid AS rn, s.decision_id, s.buyer_id, s.policyholder_id, s.requested_amount, s.approved_amount,
               s.decision_type, s.decision_date, s.reason, b.buyer_sk, h.policyholder_sk
        FROM stg_credit_decisions s
        {_as_of("b", "dim_buyer", "buyer_id", "s.buyer_id", "s.decision_date")}
        {_as_of("h", "dim_policyholder", "policyholder_id", "s.policyholder_id", "s.decision_date")}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY s.rowid ORDER BY b.buyer_sk, h.policyholder_sk) = 1
        """,
    )
    good = "buyer_sk IS NOT NULL AND policyholder_sk IS NOT NULL"
    for (decision_id,) in con.execute(
        f"SELECT decision_id FROM bulk_decision WHERE NOT ({good}) ORDER BY rn"
    ).fetchall():
        quarantine(
            con,
            Reject(
                record_key=decision_id,
                rule_id="decision_party_fk",
                reason="buyer or policyholder is not effective on the decision date",
                source="credit_decisions",
                batch_id=batch_id,
                payload={"decision_id": decision_id},
            ),
        )
    _require(con, "bulk_decision", ["requested_amount", "approved_amount"], good)
    con.execute(
        f"DELETE FROM fact_credit_decision WHERE decision_id IN (SELECT decision_id FROM bulk_decision WHERE {good})"
    )
    con.execute(
        f"""
        INSERT INTO fact_credit_decision
        SELECT decision_id, buyer_id, buyer_sk, policyholder_id, policyholder_sk, CAST(requested_amount AS DOUBLE),
               CAST(approved_amount AS DOUBLE), decision_type, CAST(decision_date AS DATE), reason, ?
        FROM bulk_decision WHERE {good}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY decision_id ORDER BY rn DESC) = 1
        ORDER BY rn
        """,
        [batch_id],
    )
    loaded = con.execute(f"SELECT COUNT(*) FROM bulk_decision WHERE {good}").fetchone()[0]
    con.execute("DROP TABLE bulk_decision")
    return int(loaded)


def load_credit_exposure(con: duckdb.DuckDBPyConnection, batch_id: str) -> dict[str, int]:
    """Load monthly limit exposure in bulk. Rows over the limit without a flag are rejected."""
    ensure_snapshot_tables(con)
    _resolve(
        con,
        "bulk_exposure",
        f"""
        SELECT s.rowid AS rn, s.month_end, s.policyholder_id, s.buyer_id, s.policy_id, s.currency_code,
               CAST(s.approved_limit AS DOUBLE) AS approved, CAST(s.utilized_amount AS DOUBLE) AS utilized,
               COALESCE(lower(trim(s.over_limit_flag, {_BLANKS})) IN ('true', '1', 'yes'), false) AS flagged,
               b.buyer_sk, b.country_code, b.industry, b.risk_grade, h.policyholder_sk
        FROM stg_exposure_month s
        {_as_of("b", "dim_buyer", "buyer_id", "s.buyer_id", "s.month_end")}
        {_as_of("h", "dim_policyholder", "policyholder_id", "s.policyholder_id", "s.month_end")}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY s.rowid ORDER BY b.buyer_sk, h.policyholder_sk) = 1
        """,
    )
    _require(con, "bulk_exposure", ["approved", "utilized"])
    over = "utilized > approved AND NOT flagged"
    good = f"NOT ({over}) AND buyer_sk IS NOT NULL AND policyholder_sk IS NOT NULL"
    bad = con.execute(
        f"SELECT month_end, policyholder_id, buyer_id, policy_id, {over} "
        f"FROM bulk_exposure WHERE NOT ({good}) ORDER BY rn"
    ).fetchall()
    for month_end, holder_id, buyer_id, policy_id, over_limit in bad:
        quarantine(
            con,
            Reject(
                record_key=f"{month_end}|{holder_id}|{buyer_id}",
                rule_id="exposure_within_limit" if over_limit else "exposure_party_fk",
                reason="utilized exposure exceeds the approved limit without over_limit_flag"
                if over_limit
                else "buyer or policyholder is not effective at month end",
                source="exposure_month",
                batch_id=batch_id,
                payload={
                    "month_end": month_end,
                    "policyholder_id": holder_id,
                    "buyer_id": buyer_id,
                    "policy_id": policy_id,
                },
            ),
        )
    con.execute(
        """
        DELETE FROM fact_credit_exposure_month f USING bulk_exposure s
        WHERE f.month_end = CAST(s.month_end AS DATE) AND f.policyholder_id = s.policyholder_id
          AND f.buyer_id = s.buyer_id AND s.buyer_sk IS NOT NULL AND s.policyholder_sk IS NOT NULL
          AND NOT (s.utilized > s.approved AND NOT s.flagged)
        """
    )
    con.execute(
        f"""
        INSERT INTO fact_credit_exposure_month
        SELECT CAST(month_end AS DATE), policyholder_id, policyholder_sk, buyer_id, buyer_sk, country_code, industry,
               risk_grade, policy_id, approved, utilized, CASE WHEN approved = 0 THEN NULL ELSE utilized / approved END,
               flagged, currency_code, ?
        FROM bulk_exposure WHERE {good}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY CAST(month_end AS DATE), policyholder_id, buyer_id ORDER BY rn DESC) = 1
        ORDER BY rn
        """,
        [batch_id],
    )
    loaded = con.execute(f"SELECT COUNT(*) FROM bulk_exposure WHERE {good}").fetchone()[0]
    con.execute("DROP TABLE bulk_exposure")
    return {"loaded": int(loaded), "rejected": len(bad)}
