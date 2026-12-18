"""Periodic snapshots, the claims accumulating snapshot, and credit-limit facts."""

from __future__ import annotations

import duckdb

from warehouse.dims import lookup_as_of
from warehouse.quarantine import Reject, quarantine


def ensure_snapshot_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_credit_decision (
            decision_id VARCHAR,
            buyer_id VARCHAR,
            buyer_sk BIGINT,
            policyholder_id VARCHAR,
            policyholder_sk BIGINT,
            requested_amount DOUBLE,
            approved_amount DOUBLE,
            decision_type VARCHAR,
            decision_date DATE,
            reason VARCHAR,
            batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_credit_exposure_month (
            month_end DATE,
            policyholder_id VARCHAR,
            policyholder_sk BIGINT,
            buyer_id VARCHAR,
            buyer_sk BIGINT,
            country_code VARCHAR,
            industry VARCHAR,
            risk_grade VARCHAR,
            policy_id VARCHAR,
            approved_limit DOUBLE,
            utilized_amount DOUBLE,
            utilization_pct DOUBLE,
            over_limit_flag BOOLEAN,
            currency_code VARCHAR,
            batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_policy_exposure_month (
            month_end DATE,
            policy_id VARCHAR,
            written_amount DOUBLE,
            earned_amount DOUBLE,
            paid_amount DOUBLE,
            batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_claim_lifecycle (
            claim_id VARCHAR,
            policy_id VARCHAR,
            reported_at TIMESTAMP,
            first_paid_at TIMESTAMP,
            latest_reserve DOUBLE,
            total_paid DOUBLE,
            status VARCHAR,
            batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mart_loss_ratio (
            policy_id VARCHAR,
            earned_amount DOUBLE,
            incurred_amount DOUBLE,
            loss_ratio DOUBLE,
            batch_id VARCHAR
        )
        """
    )


def load_credit_decisions(con: duckdb.DuckDBPyConnection, batch_id: str) -> int:
    ensure_snapshot_tables(con)
    rows = con.execute(
        """
        SELECT decision_id, buyer_id, policyholder_id, requested_amount, approved_amount,
               decision_type, decision_date, reason
        FROM stg_credit_decisions
        """
    ).fetchall()
    loaded = 0
    for row in rows:
        decision_id, buyer_id, holder_id, requested, approved, decision_type, decision_date, reason = row
        when = str(decision_date)
        buyer = lookup_as_of(con, "dim_buyer", "buyer_id", buyer_id, when, ["buyer_sk"])
        holder = lookup_as_of(
            con,
            "dim_policyholder",
            "policyholder_id",
            holder_id,
            when,
            ["policyholder_sk"],
        )
        if buyer is None or holder is None:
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
            continue
        con.execute("DELETE FROM fact_credit_decision WHERE decision_id = ?", [decision_id])
        con.execute(
            """
            INSERT INTO fact_credit_decision
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CAST(? AS DATE), ?, ?)
            """,
            [
                decision_id,
                buyer_id,
                buyer[0],
                holder_id,
                holder[0],
                float(requested),
                float(approved),
                decision_type,
                when,
                reason,
                batch_id,
            ],
        )
        loaded += 1
    return loaded


def _flag(value: str) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def load_credit_exposure(con: duckdb.DuckDBPyConnection, batch_id: str) -> dict[str, int]:
    """Monthly limit exposure. Rows over the limit without a flag are quarantined."""
    ensure_snapshot_tables(con)
    rows = con.execute(
        """
        SELECT month_end, policyholder_id, buyer_id, policy_id, approved_limit,
               utilized_amount, currency_code, over_limit_flag
        FROM stg_exposure_month
        """
    ).fetchall()
    loaded = rejected = 0
    for month_end, holder_id, buyer_id, policy_id, approved, utilized, currency, flag_text in rows:
        when = str(month_end)
        approved_f = float(approved)
        utilized_f = float(utilized)
        flagged = _flag(flag_text)
        payload = {
            "month_end": when,
            "policyholder_id": holder_id,
            "buyer_id": buyer_id,
            "policy_id": policy_id,
        }
        if utilized_f > approved_f and not flagged:
            quarantine(
                con,
                Reject(
                    record_key=f"{when}|{holder_id}|{buyer_id}",
                    rule_id="exposure_within_limit",
                    reason="utilized exposure exceeds the approved limit without over_limit_flag",
                    source="exposure_month",
                    batch_id=batch_id,
                    payload=payload,
                ),
            )
            rejected += 1
            continue
        buyer = lookup_as_of(
            con,
            "dim_buyer",
            "buyer_id",
            buyer_id,
            when,
            ["buyer_sk", "country_code", "industry", "risk_grade"],
        )
        holder = lookup_as_of(
            con,
            "dim_policyholder",
            "policyholder_id",
            holder_id,
            when,
            ["policyholder_sk"],
        )
        if buyer is None or holder is None:
            quarantine(
                con,
                Reject(
                    record_key=f"{when}|{holder_id}|{buyer_id}",
                    rule_id="exposure_party_fk",
                    reason="buyer or policyholder is not effective at month end",
                    source="exposure_month",
                    batch_id=batch_id,
                    payload=payload,
                ),
            )
            rejected += 1
            continue
        utilization = None if approved_f == 0 else utilized_f / approved_f
        con.execute(
            """
            DELETE FROM fact_credit_exposure_month
            WHERE month_end = CAST(? AS DATE) AND policyholder_id = ? AND buyer_id = ?
            """,
            [when, holder_id, buyer_id],
        )
        con.execute(
            """
            INSERT INTO fact_credit_exposure_month
            VALUES (
                CAST(? AS DATE), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                when,
                holder_id,
                holder[0],
                buyer_id,
                buyer[0],
                buyer[1],
                buyer[2],
                buyer[3],
                policy_id,
                approved_f,
                utilized_f,
                utilization,
                flagged,
                currency,
                batch_id,
            ],
        )
        loaded += 1
    return {"loaded": loaded, "rejected": rejected}


def build_policy_exposure(con: duckdb.DuckDBPyConnection, batch_id: str) -> None:
    """Periodic snapshot: one row per policy per month with premium and paid claims."""
    ensure_snapshot_tables(con)
    con.execute("DELETE FROM fact_policy_exposure_month")
    con.execute(
        """
        INSERT INTO fact_policy_exposure_month
        WITH premium_month AS (
            SELECT
                policy_id,
                last_day(CAST(posted_at AS DATE)) AS month_end,
                SUM(written_amount) AS written_amount,
                SUM(earned_amount) AS earned_amount
            FROM fact_premium
            GROUP BY 1, 2
        ),
        paid_month AS (
            SELECT
                policy_id,
                last_day(CAST(txn_at AS DATE)) AS month_end,
                SUM(amount) AS paid_amount
            FROM fact_claim
            WHERE txn_type = 'paid'
            GROUP BY 1, 2
        ),
        keys AS (
            SELECT policy_id, month_end FROM premium_month
            UNION
            SELECT policy_id, month_end FROM paid_month
        )
        SELECT
            keys.month_end,
            keys.policy_id,
            COALESCE(premium_month.written_amount, 0),
            COALESCE(premium_month.earned_amount, 0),
            COALESCE(paid_month.paid_amount, 0),
            ?
        FROM keys
        LEFT JOIN premium_month
          ON keys.policy_id = premium_month.policy_id
         AND keys.month_end = premium_month.month_end
        LEFT JOIN paid_month
          ON keys.policy_id = paid_month.policy_id
         AND keys.month_end = paid_month.month_end
        """,
        [batch_id],
    )


def build_claim_lifecycle(con: duckdb.DuckDBPyConnection, batch_id: str) -> None:
    """Accumulating snapshot: one row per claim, updated as movements arrive."""
    ensure_snapshot_tables(con)
    con.execute("DELETE FROM fact_claim_lifecycle")
    con.execute(
        """
        INSERT INTO fact_claim_lifecycle
        WITH base AS (
            SELECT
                claim_id,
                MIN(policy_id) AS policy_id,
                MIN(CASE WHEN txn_type = 'reported' THEN txn_at END) AS reported_at,
                MIN(CASE WHEN txn_type = 'paid' THEN txn_at END) AS first_paid_at,
                SUM(CASE WHEN txn_type = 'paid' THEN amount ELSE 0 END) AS total_paid,
                MAX(CASE WHEN txn_type = 'closed' THEN 1 ELSE 0 END) AS is_closed
            FROM fact_claim
            GROUP BY claim_id
        ),
        latest_reserve AS (
            SELECT claim_id, amount AS latest_reserve
            FROM (
                SELECT
                    claim_id,
                    amount,
                    ROW_NUMBER() OVER (PARTITION BY claim_id ORDER BY txn_at DESC) AS rn
                FROM fact_claim
                WHERE txn_type = 'reserve'
            )
            WHERE rn = 1
        )
        SELECT
            base.claim_id,
            base.policy_id,
            base.reported_at,
            base.first_paid_at,
            COALESCE(latest_reserve.latest_reserve, 0),
            base.total_paid,
            CASE WHEN base.is_closed = 1 THEN 'closed' ELSE 'open' END,
            ?
        FROM base
        LEFT JOIN latest_reserve ON base.claim_id = latest_reserve.claim_id
        """,
        [batch_id],
    )


def build_loss_ratio(con: duckdb.DuckDBPyConnection, batch_id: str) -> None:
    """Incurred (paid + latest reserve) divided by earned premium, per current policy."""
    ensure_snapshot_tables(con)
    con.execute("DELETE FROM mart_loss_ratio")
    con.execute(
        """
        INSERT INTO mart_loss_ratio
        WITH earned AS (
            SELECT policy_id, SUM(earned_amount) AS earned_amount
            FROM fact_premium
            GROUP BY 1
        ),
        incurred AS (
            SELECT policy_id, SUM(total_paid + latest_reserve) AS incurred_amount
            FROM fact_claim_lifecycle
            GROUP BY 1
        )
        SELECT
            earned.policy_id,
            earned.earned_amount,
            COALESCE(incurred.incurred_amount, 0),
            CASE
                WHEN earned.earned_amount = 0 THEN NULL
                ELSE COALESCE(incurred.incurred_amount, 0) / earned.earned_amount
            END,
            ?
        FROM earned
        LEFT JOIN incurred ON earned.policy_id = incurred.policy_id
        """,
        [batch_id],
    )


def build_snapshots(con: duckdb.DuckDBPyConnection, batch_id: str) -> dict[str, int]:
    decisions = load_credit_decisions(con, batch_id)
    exposure = load_credit_exposure(con, batch_id)
    build_policy_exposure(con, batch_id)
    build_claim_lifecycle(con, batch_id)
    build_loss_ratio(con, batch_id)
    return {
        "decisions": decisions,
        "exposure_loaded": int(exposure["loaded"]),
        "exposure_rejected": int(exposure["rejected"]),
    }
