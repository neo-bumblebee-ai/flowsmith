"""The tables Superset reads, built from the same warehouse as docs/report.

Each query runs on the DuckDB warehouse. ``publish`` copies the results to the ``bi`` schema in
Postgres in one transaction, so a reader never sees half a refresh. Every money table carries
``currency_code``: amounts are never added across currencies.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_report as report  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402

SCHEMA = "bi"
MONEY = report.MONEY
AS_OF = report.AS_OF
_F, _C = report.POLICY.format("f"), report.POLICY.format("c")
_LINE = "upper(p.line_of_business[1]) || replace(p.line_of_business[2:], '_', ' ') AS line_of_business"

QUERIES = {
    "line_performance": f"""
        WITH w AS (
            SELECT d.product_code, f.currency_code, SUM(CAST(f.written_amount AS {MONEY})) AS written
            FROM fact_premium f JOIN {_F} GROUP BY ALL
        ),
        e AS (
            SELECT d.product_code, f.currency_code, SUM(f.earned_amount) AS earned
            FROM fact_earned_premium_month f JOIN {_F} WHERE f.month_end <= DATE '{AS_OF}' GROUP BY ALL
        ),
        c AS (
            SELECT product_code, currency_code, SUM(total_paid) AS paid,
                   SUM(latest_reserve) FILTER (WHERE status <> 'closed') AS open_reserve,
                   COUNT(*) AS claims, COUNT(*) FILTER (WHERE status <> 'closed') AS open_claims
            FROM mart_claim_status GROUP BY ALL
        )
        SELECT {_LINE}, p.product_code, k.currency_code,
               CAST(COALESCE(w.written, 0) AS {MONEY}) AS written_amount,
               CAST(COALESCE(e.earned, 0) AS {MONEY}) AS earned_amount,
               CAST(COALESCE(c.paid, 0) AS {MONEY}) AS paid_amount,
               CAST(COALESCE(c.open_reserve, 0) AS {MONEY}) AS open_reserve,
               COALESCE(c.claims, 0) AS claims, COALESCE(c.open_claims, 0) AS open_claims
        FROM dim_product p CROSS JOIN dim_currency k
        LEFT JOIN w USING (product_code, currency_code)
        LEFT JOIN e USING (product_code, currency_code)
        LEFT JOIN c USING (product_code, currency_code)
        ORDER BY ALL
    """,
    "month_performance": f"""
        WITH amounts AS (
            SELECT last_day(CAST(f.posted_at AS DATE)) AS month_end, d.product_code, f.currency_code,
                   CAST(f.written_amount AS {MONEY}) AS written, 0 AS earned, 0 AS paid
            FROM fact_premium f JOIN {_F}
            UNION ALL
            SELECT f.month_end, d.product_code, f.currency_code, 0, f.earned_amount, 0
            FROM fact_earned_premium_month f JOIN {_F} WHERE f.month_end <= DATE '{AS_OF}'
            UNION ALL
            SELECT last_day(CAST(c.txn_at AS DATE)), d.product_code, d.currency_code, 0, 0,
                   CAST(c.amount AS {MONEY})
            FROM fact_claim c JOIN {_C} WHERE c.txn_type = 'paid'
        )
        SELECT a.month_end, {_LINE}, a.product_code, a.currency_code,
               CAST(SUM(a.written) AS {MONEY}) AS written_amount,
               CAST(SUM(a.earned) AS {MONEY}) AS earned_amount,
               CAST(SUM(a.paid) AS {MONEY}) AS paid_amount
        FROM amounts a LEFT JOIN dim_product p USING (product_code)
        GROUP BY ALL ORDER BY ALL
    """,
    "claim_status": f"""
        SELECT s.claim_id, s.policy_id, {_LINE}, s.product_code, s.currency_code, s.status,
               CAST(l.reported_at AS DATE) AS reported_on, s.latest_reserve, s.total_paid, s.days_to_first_payment
        FROM mart_claim_status s
        JOIN fact_claim_lifecycle l USING (claim_id)
        LEFT JOIN dim_product p ON p.product_code = s.product_code
        ORDER BY s.claim_id
    """,
    "credit_month": f"""
        SELECT month_end, currency_code, risk_grade, COUNT(*) AS limits,
               CAST(SUM(CAST(approved_limit AS {MONEY})) AS {MONEY}) AS approved_limit,
               CAST(SUM(CAST(utilized_amount AS {MONEY})) AS {MONEY}) AS utilized_amount,
               COUNT(*) FILTER (WHERE over_limit_flag) AS over_limit
        FROM fact_credit_exposure_month GROUP BY ALL ORDER BY ALL
    """,
    "credit_watchlist": """
        SELECT w.buyer_id, w.policyholder_id, b.industry, b.country_code, w.risk_grade, w.currency_code,
               w.month_end, w.approved_limit, w.utilized_amount,
               CAST(w.utilization_pct AS DOUBLE) AS utilization_pct, w.over_limit_flag
        FROM mart_credit_watchlist w
        LEFT JOIN dim_buyer b ON b.buyer_id = w.buyer_id AND b.is_current
        ORDER BY w.policyholder_id, w.buyer_id
    """,
    "loss_triangle": """
        SELECT currency_code, origin_month, dev_month, 'M' || lpad(CAST(dev_month AS VARCHAR), 2, '0') AS development,
               cumulative_paid
        FROM bi_loss_triangle ORDER BY ALL
    """,
    "load_health": "SELECT * FROM mart_load_health ORDER BY batch_id",
}

_PG_TYPES = {"BIGINT": "bigint", "INTEGER": "bigint", "HUGEINT": "bigint", "DOUBLE": "double precision"}


def _pg_type(duck: str) -> str:
    if duck.startswith("DECIMAL"):
        return duck.replace("DECIMAL", "numeric")
    return _PG_TYPES.get(duck, {"VARCHAR": "text", "DATE": "date", "BOOLEAN": "boolean"}.get(duck, "text"))


def extract(work: Path) -> dict[str, dict[str, Any]]:
    """Build the warehouse in ``work`` and return each table's columns, Postgres types and rows."""
    db, _, _ = report._load(work)
    con = connect(db)
    try:
        con.execute(
            "CREATE TABLE bi_loss_triangle "
            f"(currency_code VARCHAR, origin_month VARCHAR, dev_month BIGINT, cumulative_paid {MONEY})"
        )
        for (currency,) in con.execute("SELECT currency_code FROM dim_currency ORDER BY 1").fetchall():
            report._triangle(con, currency)
            con.execute(
                "INSERT INTO bi_loss_triangle SELECT ?, strftime(CAST(origin_month AS DATE), '%Y-%m'), dev_month, "
                "cumulative_paid FROM mart_loss_triangle WHERE cumulative_paid IS NOT NULL",
                [currency],
            )
        tables = {}
        for name, sql in QUERIES.items():
            cur = con.execute(sql)
            columns = {col[0]: _pg_type(str(col[1])) for col in cur.description}
            tables[name] = {"columns": columns, "rows": cur.fetchall()}
        return tables
    finally:
        con.close()


def publish(tables: dict[str, dict[str, Any]], dsn: str) -> dict[str, int]:
    """Replace the ``bi`` tables in Postgres in one transaction. Returns the row count of each."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(dsn) as con, con.cursor() as cur:
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(SCHEMA)))
        for name, table in tables.items():
            target = sql.Identifier(SCHEMA, name)
            columns = sql.SQL(", ").join(
                sql.SQL("{} {}").format(sql.Identifier(col), sql.SQL(kind)) for col, kind in table["columns"].items()
            )
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(target))
            cur.execute(sql.SQL("CREATE TABLE {} ({})").format(target, columns))
            with cur.copy(sql.SQL("COPY {} FROM STDIN").format(target)) as copy:
                for row in table["rows"]:
                    copy.write_row(row)
    return {name: len(table["rows"]) for name, table in tables.items()}
