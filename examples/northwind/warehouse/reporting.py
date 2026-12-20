"""Reporting marts on top of the facts and dimensions, and one JSON export for the dashboard.

Every mart is rebuilt in full inside one transaction, so a refresh is safe to repeat and a
reader never sees a half-built table. Amounts are never added across currencies: every money
mart keeps ``currency_code`` in its grain.

    python -m warehouse.reporting --db runs/northwind.duckdb
    python -m warehouse.reporting --demo     # run the sample daily load first, then refresh
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

import duckdb

from warehouse.daily import DEMO_INBOX, run_daily
from warehouse.sqlutil import connect, ident, table_exists

MARTS = ("mart_premium_month", "mart_claim_status", "mart_credit_watchlist", "mart_load_health")

_ORDER = {
    "mart_premium_month": "month_end, product_code, currency_code",
    "mart_claim_status": "claim_id",
    "mart_credit_watchlist": "utilization_pct DESC, policyholder_id, buyer_id",
    "mart_load_health": "batch_id",
}

_PREMIUM_MONTH = """
CREATE OR REPLACE TABLE mart_premium_month AS
SELECT
    last_day(CAST(f.posted_at AS DATE)) AS month_end,
    f.product_code,
    p.line_of_business,
    f.currency_code,
    CAST(SUM(f.written_amount) AS DECIMAL(18,2)) AS written_amount,
    CAST(SUM(f.earned_amount) AS DECIMAL(18,2)) AS earned_amount,
    COUNT(*) AS premium_count
FROM fact_premium f
LEFT JOIN dim_product p ON p.product_code = f.product_code
GROUP BY ALL
"""

_CLAIM_STATUS = """
CREATE OR REPLACE TABLE mart_claim_status AS
SELECT
    c.claim_id,
    c.policy_id,
    d.product_code,
    d.currency_code,
    c.status,
    CAST(c.latest_reserve AS DECIMAL(18,2)) AS latest_reserve,
    CAST(c.total_paid AS DECIMAL(18,2)) AS total_paid,
    date_diff('day', CAST(c.reported_at AS DATE), CAST(c.first_paid_at AS DATE)) AS days_to_first_payment
FROM fact_claim_lifecycle c
LEFT JOIN dim_policy d ON d.policy_id = c.policy_id AND d.is_current
"""

_CREDIT_WATCHLIST = """
CREATE OR REPLACE TABLE mart_credit_watchlist AS
SELECT
    policyholder_id,
    buyer_id,
    month_end,
    risk_grade,
    currency_code,
    CAST(approved_limit AS DECIMAL(18,2)) AS approved_limit,
    CAST(utilized_amount AS DECIMAL(18,2)) AS utilized_amount,
    utilization_pct,
    over_limit_flag
FROM fact_credit_exposure_month
QUALIFY ROW_NUMBER() OVER (PARTITION BY policyholder_id, buyer_id ORDER BY month_end DESC) = 1
"""


def _count_by_batch(con: duckdb.DuckDBPyConnection, table: str, where: str) -> str:
    """A subquery of (batch_id, n) for one audit table, or an empty one when the table is absent."""
    if not table_exists(con, table):
        return "(SELECT NULL::VARCHAR AS batch_id, 0 AS n WHERE false)"
    return f"(SELECT batch_id, COUNT(*) AS n FROM {ident(table)} WHERE {where} GROUP BY batch_id)"


def _load_health_sql(con: duckdb.DuckDBPyConnection) -> str:
    parts = {
        "dq_rules": ("dq_result", "true"),
        "dq_block_failures": ("dq_result", "severity = 'block' AND NOT passed"),
        "dq_warn_failures": ("dq_result", "severity = 'warn' AND NOT passed"),
        "open_rejects": ("error_reject", "status = 'open'"),
        "open_late": ("late_arriving", "status = 'open'"),
        "drift_warned": ("dq_schema_drift", "decision = 'warn'"),
        "drift_blocked": ("dq_schema_drift", "decision = 'block'"),
    }
    columns = ",\n    ".join(f"COALESCE({name}.n, 0) AS {name}" for name in parts)
    joins = "\n".join(
        f"LEFT JOIN {_count_by_batch(con, table, where)} {name} ON {name}.batch_id = b.batch_id"
        for name, (table, where) in parts.items()
    )
    return f"""
CREATE OR REPLACE TABLE mart_load_health AS
SELECT
    b.batch_id,
    b.steps_succeeded,
    b.steps_failed,
    {columns}
FROM (
    SELECT
        batch_id,
        COUNT(*) FILTER (WHERE status = 'succeeded') AS steps_succeeded,
        COUNT(*) FILTER (WHERE status <> 'succeeded') AS steps_failed
    FROM batch_control
    GROUP BY batch_id
) b
{joins}
"""


def build_reports(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Rebuild every reporting mart in one transaction and return the row count of each."""
    con.execute("BEGIN")
    try:
        con.execute(_PREMIUM_MONTH)
        con.execute(_CLAIM_STATUS)
        con.execute(_CREDIT_WATCHLIST)
        con.execute(_load_health_sql(con))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {name: con.execute(f"SELECT COUNT(*) FROM {ident(name)}").fetchone()[0] for name in MARTS}


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[dict]:
    cur = con.execute(sql)
    names = [col[0] for col in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def export_report(con: duckdb.DuckDBPyConnection) -> dict:
    """Return the marts as plain rows in a fixed order, plus headline totals per currency."""
    report: dict = {name: _rows(con, f"SELECT * FROM {ident(name)} ORDER BY {_ORDER[name]}") for name in MARTS}
    report["totals_by_currency"] = _rows(
        con,
        """
        SELECT
            p.currency_code,
            p.written_amount,
            p.earned_amount,
            COALESCE(c.total_paid, 0) AS total_paid,
            COALESCE(c.open_reserve, 0) AS open_reserve
        FROM (
            SELECT currency_code, SUM(written_amount) AS written_amount, SUM(earned_amount) AS earned_amount
            FROM mart_premium_month GROUP BY currency_code
        ) p
        LEFT JOIN (
            SELECT
                currency_code,
                SUM(total_paid) AS total_paid,
                SUM(latest_reserve) FILTER (WHERE status <> 'closed') AS open_reserve
            FROM mart_claim_status GROUP BY currency_code
        ) c USING (currency_code)
        ORDER BY p.currency_code
        """,
    )
    return report


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Refresh the Northwind reporting marts.")
    parser.add_argument("--db", type=Path, help="DuckDB file")
    parser.add_argument("--out", type=Path, help="write the report as JSON to this file")
    parser.add_argument("--demo", action="store_true", help="run the sample daily load in a temp dir first")
    args = parser.parse_args(argv)
    if args.demo:
        work = Path(tempfile.mkdtemp(prefix="northwind-report-"))
        args.db = work / "northwind.duckdb"
        inbox = work / "inbox"
        inbox.mkdir()
        for name in DEMO_INBOX:
            shutil.copy(root / "data" / name, inbox / name)
        run_daily(
            args.db,
            root / "data",
            "2024-12-31",
            rules_path=root / "dq" / "rules.yaml",
            outbox=work / "outbox",
            inbox=inbox,
            notifiers=[],
        )
    if args.db is None:
        parser.error("--db is required unless --demo is set")
    con = connect(args.db)
    try:
        counts = build_reports(con)
        text = json.dumps(export_report(con), indent=2, default=str, sort_keys=True)
    finally:
        con.close()
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
        print(json.dumps(counts))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
