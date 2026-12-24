"""The tables Superset reads, built from the same warehouse as docs/report.

Each query runs on the DuckDB warehouse. ``publish`` copies the results to the ``bi`` schema in
Postgres in one transaction, so a reader never sees half a refresh. Every money table carries
``currency_code``: amounts are never added across currencies.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_report as report  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402

SCHEMA = "bi"
READER = "bi_reader"
# Superset refuses sub-queries in a visitor's chart expression, but these run SQL handed to them as
# text, wait, or hold locks. Postgres lets every login call them unless told otherwise.
BLOCKED_FUNCTIONS = r"^((query|table|schema|database|cursor)_to_xml|pg_sleep|pg_(try_)?advisory_|ts_stat$)"
MONEY = report.MONEY
AS_OF = report.AS_OF


def _title(column: str) -> str:
    return f"upper({column}[1]) || replace({column}[2:], '_', ' ')"


def _grade_rank(column: str) -> str:
    grades = " ".join(f"WHEN '{grade}' THEN '{n}. {grade}'" for n, grade in enumerate(("A", "BBB", "BB", "B"), start=1))
    return f"CASE {column} {grades} ELSE '5. CCC' END"


# One row per policy with everything a reader may filter by. Every policy-level table joins it,
# so a dashboard filter on any of these names reaches every chart.
_POLICY_VIEW = f"""
CREATE OR REPLACE TABLE bi_policy AS
WITH size AS (SELECT policy_id, SUM(written_amount) AS written FROM fact_premium GROUP BY 1)
SELECT d.policy_id, h.name AS client_name, hc.name AS client_country, h.country_code AS client_country_code,
       hc.region AS client_region, b.name AS broker_name, {_title("p.line_of_business")} AS line_of_business,
       {_title("d.status")} AS policy_status, d.currency_code, CAST(d.inception_date AS DATE) AS inception_on,
       CASE WHEN size.written < 15000 THEN '1. Under 15k' WHEN size.written < 40000 THEN '2. 15k to 40k'
            WHEN size.written < 80000 THEN '3. 40k to 80k' WHEN size.written < 150000 THEN '4. 80k to 150k'
            ELSE '5. Over 150k' END AS premium_band
FROM dim_policy d
JOIN dim_policyholder h ON h.policyholder_id = d.policyholder_id AND h.is_current
JOIN dim_country hc ON hc.country_code = h.country_code
JOIN dim_broker b ON b.broker_id = d.broker_id
JOIN dim_product p ON p.product_code = d.product_code
LEFT JOIN size ON size.policy_id = d.policy_id
WHERE d.is_current
"""
_ATTRS = (
    "v.client_name, v.client_country, v.client_country_code, v.client_region, v.broker_name, v.line_of_business, "
    "v.policy_status, v.premium_band, v.currency_code"
)
# The reserve a claim holds after each transaction. A closed claim holds none.
_RESERVES = f"""
    SELECT claim_id, policy_id, txn_at, claim_txn_id,
           CASE WHEN txn_type = 'closed' THEN 0 ELSE CAST(amount AS {MONEY}) END AS held
    FROM fact_claim WHERE txn_type IN ('reserve', 'closed')
"""

QUERIES = {
    "policy": f"""
        WITH w AS (SELECT policy_id, SUM(CAST(written_amount AS {MONEY})) AS written FROM fact_premium GROUP BY 1),
        e AS (SELECT policy_id, SUM(earned_amount) AS earned FROM fact_earned_premium_month
              WHERE month_end <= DATE '{AS_OF}' GROUP BY 1),
        c AS (SELECT policy_id, SUM(total_paid) AS paid, COUNT(*) AS claims,
                     SUM(latest_reserve) FILTER (WHERE status <> 'closed') AS reserve
              FROM mart_claim_status GROUP BY 1)
        SELECT v.policy_id, {_ATTRS}, v.inception_on,
               CAST(COALESCE(w.written, 0) AS {MONEY}) AS written_amount,
               CAST(COALESCE(e.earned, 0) AS {MONEY}) AS earned_amount,
               CAST(COALESCE(u.unearned_amount, 0) AS {MONEY}) AS unearned_amount,
               CAST(COALESCE(c.paid, 0) AS {MONEY}) AS paid_amount,
               CAST(COALESCE(c.reserve, 0) AS {MONEY}) AS open_reserve, COALESCE(c.claims, 0) AS claims
        FROM bi_policy v LEFT JOIN w USING (policy_id) LEFT JOIN e USING (policy_id) LEFT JOIN c USING (policy_id)
        LEFT JOIN mart_unearned_premium u ON u.policy_id = v.policy_id
        ORDER BY v.policy_id
    """,
    "policy_month": f"""
        WITH moves AS (
            SELECT policy_id, txn_at, held - COALESCE(LAG(held) OVER (
                       PARTITION BY claim_id ORDER BY txn_at, claim_txn_id), 0) AS change
            FROM ({_RESERVES})
        ),
        amounts AS (
            SELECT policy_id, last_day(CAST(posted_at AS DATE)) AS month_end,
                   CAST(written_amount AS {MONEY}) AS written, 0 AS earned, 0 AS paid, 0 AS reserve
            FROM fact_premium
            UNION ALL
            SELECT policy_id, month_end, 0, earned_amount, 0, 0
            FROM fact_earned_premium_month WHERE month_end <= DATE '{AS_OF}'
            UNION ALL
            SELECT policy_id, last_day(CAST(txn_at AS DATE)), 0, 0, CAST(amount AS {MONEY}), 0
            FROM fact_claim WHERE txn_type = 'paid'
            UNION ALL
            SELECT policy_id, last_day(CAST(txn_at AS DATE)), 0, 0, 0, change FROM moves
        )
        SELECT a.month_end, a.policy_id, {_ATTRS},
               CAST(SUM(a.written) AS {MONEY}) AS written_amount, CAST(SUM(a.earned) AS {MONEY}) AS earned_amount,
               CAST(SUM(a.paid) AS {MONEY}) AS paid_amount, CAST(SUM(a.reserve) AS {MONEY}) AS reserve_change
        FROM amounts a JOIN bi_policy v USING (policy_id)
        GROUP BY ALL ORDER BY a.month_end, a.policy_id
    """,
    "claim": f"""
        SELECT s.claim_id, s.policy_id, {_ATTRS}, {_title("s.status")} AS claim_status,
               CAST(l.reported_at AS DATE) AS reported_on, strftime(l.reported_at, '%Y-%m') AS origin_month,
               date_diff('day', CAST(l.reported_at AS DATE), DATE '{AS_OF}') AS age_days,
               s.days_to_first_payment, s.total_paid AS paid_amount,
               CASE WHEN s.status = 'closed' THEN 0 ELSE s.latest_reserve END AS open_reserve
        FROM mart_claim_status s JOIN fact_claim_lifecycle l USING (claim_id)
        JOIN bi_policy v ON v.policy_id = s.policy_id
        ORDER BY s.claim_id
    """,
    # Cumulative paid per claim and development month, so the triangle still adds up under any filter.
    "claim_development": f"""
        WITH origin AS (
            SELECT claim_id, policy_id, date_trunc('month', MIN(txn_at)) AS month
            FROM fact_claim WHERE txn_type = 'reported' GROUP BY ALL
        ),
        grid AS (
            SELECT o.*, dev FROM origin o,
            LATERAL (SELECT unnest(range(0, date_diff('month', o.month, DATE '{AS_OF}') + 1)) AS dev)
        ),
        paid AS (
            SELECT claim_id, date_trunc('month', txn_at) AS month, SUM(CAST(amount AS {MONEY})) AS amount
            FROM fact_claim WHERE txn_type = 'paid' GROUP BY ALL
        )
        SELECT g.claim_id, {_ATTRS}, strftime(g.month, '%Y-%m') AS origin_month, g.dev AS dev_month,
               'M' || lpad(CAST(g.dev AS VARCHAR), 2, '0') AS development,
               CAST(COALESCE(SUM(p.amount), 0) AS {MONEY}) AS cumulative_paid
        FROM grid g JOIN bi_policy v ON v.policy_id = g.policy_id
        LEFT JOIN paid p ON p.claim_id = g.claim_id AND date_diff('month', g.month, p.month) <= g.dev
        GROUP BY ALL ORDER BY g.claim_id, g.dev
    """,
    "credit_exposure": f"""
        SELECT f.month_end, b.legal_name AS buyer_name, {_title("f.industry")} AS buyer_industry,
               bc.name AS buyer_country, f.risk_grade,
               {_grade_rank("f.risk_grade")} AS grade_rank,
               h.name AS client_name, hc.name AS client_country,
               hc.region AS client_region, v.broker_name, f.currency_code,
               CAST(f.approved_limit AS {MONEY}) AS approved_limit,
               CAST(f.utilized_amount AS {MONEY}) AS utilized_amount,
               CAST(f.approved_limit - f.utilized_amount AS {MONEY}) AS headroom,
               CAST(f.utilization_pct AS DOUBLE) AS utilization_pct, f.over_limit_flag,
               ROW_NUMBER() OVER (PARTITION BY f.policyholder_id, f.buyer_id ORDER BY f.month_end DESC) = 1 AS is_latest
        FROM fact_credit_exposure_month f
        JOIN dim_buyer b ON b.buyer_id = f.buyer_id AND b.is_current
        JOIN dim_country bc ON bc.country_code = f.country_code
        JOIN dim_policyholder h ON h.policyholder_id = f.policyholder_id AND h.is_current
        JOIN dim_country hc ON hc.country_code = h.country_code
        LEFT JOIN bi_policy v ON v.policy_id = f.policy_id
        ORDER BY f.month_end, f.policyholder_id, f.buyer_id
    """,
    "credit_decision": f"""
        SELECT f.decision_id, f.decision_date, {_title("f.decision_type")} AS decision_type,
               {_title("f.reason")} AS reason, b.legal_name AS buyer_name, {_title("b.industry")} AS buyer_industry,
               b.risk_grade, {_grade_rank("b.risk_grade")} AS grade_rank,
               h.name AS client_name, hc.name AS client_country, hc.region AS client_region,
               l.currency_code, CAST(f.requested_amount AS {MONEY}) AS requested_amount,
               CAST(f.approved_amount AS {MONEY}) AS approved_amount
        FROM fact_credit_decision f
        JOIN dim_buyer b ON b.buyer_id = f.buyer_id AND b.is_current
        JOIN dim_policyholder h ON h.policyholder_id = f.policyholder_id AND h.is_current
        JOIN dim_country hc ON hc.country_code = h.country_code
        JOIN (SELECT DISTINCT policyholder_id, buyer_id, currency_code FROM dim_credit_limit WHERE is_current) l
          ON l.policyholder_id = f.policyholder_id AND l.buyer_id = f.buyer_id
        ORDER BY f.decision_id
    """,
    "load_health": "SELECT * FROM mart_load_health ORDER BY batch_id",
    "rejected_record": f"""
        SELECT source, {_title("rule_id")} AS rule, reason, record_key, batch_id FROM error_reject
        WHERE status = 'open' ORDER BY ALL
    """,
}

_PG_TYPES = {"BIGINT": "bigint", "INTEGER": "bigint", "HUGEINT": "bigint", "DOUBLE": "double precision"}


def _pg_type(duck: str) -> str:
    if duck.startswith("DECIMAL"):
        return duck.replace("DECIMAL", "numeric")
    return _PG_TYPES.get(duck, {"VARCHAR": "text", "DATE": "date", "BOOLEAN": "boolean"}.get(duck, "text"))


def _reconciliations() -> dict[str, Any]:
    """The control totals docs/report proves, as rows. tests/test_report.py keeps that file current."""
    data = json.loads(report.OUT_JSON.read_text(encoding="utf-8"))
    groups = [("All", data["controls"])] + [(c, data["by_currency"][c]["controls"]) for c in data["currencies"]]
    rows = []
    for scope, controls in groups:
        for item in controls:
            left, right = Decimal(str(item["left"])), Decimal(str(item["right"]))
            ties = abs(left - right) <= abs(right) * Decimal(item.get("tolerance", "0"))
            rows.append((item["name"], scope, left, right, left - right, "Ties" if ties else "Breaks"))
    kinds = ("text", "text", "numeric(18,2)", "numeric(18,2)", "numeric(18,2)", "text")
    names = ("control", "scope", "left_total", "right_total", "difference", "result")
    return {"columns": dict(zip(names, kinds, strict=True)), "rows": rows}


def extract(work: Path) -> dict[str, dict[str, Any]]:
    """Build the warehouse in ``work`` and return each table's columns, Postgres types and rows."""
    db, _, _ = report._load(work)
    con = connect(db)
    try:
        con.execute(_POLICY_VIEW)
        tables = {}
        for name, sql in QUERIES.items():
            cur = con.execute(sql)
            columns = {col[0]: _pg_type(str(col[1])) for col in cur.description}
            tables[name] = {"columns": columns, "rows": cur.fetchall()}
        return tables | {"reconciliation": _reconciliations()}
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


def grant_reader(dsn: str, password: str) -> None:
    """Create the login Superset uses: it can read the dashboard tables and nothing else.

    A visitor's browser asks for chart data, so the database account behind it must not be the owner.
    """
    import psycopg
    from psycopg import sql

    role = sql.Identifier(READER)
    with psycopg.connect(dsn) as con, con.cursor() as cur:
        if cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone() is None:
            cur.execute(sql.SQL("CREATE ROLE {}").format(role))
        cur.execute(
            sql.SQL("ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 30 PASSWORD {}").format(
                role, sql.Literal(password)
            )
        )
        cur.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = '15s'").format(role))
        cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role))
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(SCHEMA)))
        # publish() drops and creates its tables, and the stream consumer creates its own in public.
        for name in (SCHEMA, "public"):
            for grant in (
                "GRANT USAGE ON SCHEMA {} TO {}",
                "GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}",
                "ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT ON TABLES TO {}",
            ):
                cur.execute(sql.SQL(grant).format(sql.Identifier(name), role))
        found = cur.execute(
            "SELECT oid::regprocedure::text FROM pg_proc "
            "WHERE pronamespace = 'pg_catalog'::regnamespace AND proname ~ %s",
            (BLOCKED_FUNCTIONS,),
        ).fetchall()
        for (signature,) in found:
            # The signature comes from Postgres itself, already quoted.
            cur.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION {} FROM PUBLIC").format(sql.SQL(signature)))
