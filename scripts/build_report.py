"""Build the Northwind management report from the warehouse (no model calls, no cost).

Generates a synthetic year of business (``scripts/northwind_book.py``), runs the closing week
through the real daily load one day at a time, builds earned premium, the loss triangles and
the reporting marts, and writes the export and a self-contained page that shows it.

    uv run python scripts/build_report.py            write docs/report/data.json and index.html
    uv run python scripts/build_report.py --check    exit 1 if the committed report is stale
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
sys.path.insert(0, str(NORTHWIND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import northwind_book as nb  # noqa: E402
import site_shared as shared  # noqa: E402
from initial_load import MODES, initial_load  # noqa: E402
from warehouse.daily import run_daily  # noqa: E402
from warehouse.earning import build_earned_premium, build_unearned  # noqa: E402
from warehouse.reporting import build_reports  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402
from warehouse.triangle import build_triangle  # noqa: E402

OUT_JSON = ROOT / "docs" / "report" / "data.json"
OUT_HTML = ROOT / "docs" / "report" / "index.html"
TEMPLATE = Path(__file__).resolve().parent / "report_template.html"
BENCH = ROOT / "docs" / "initial-load.json"  # recorded by scripts/bench_initial_load.py
AS_OF = nb.VALUATION.isoformat()
MONEY = "DECIMAL(18,2)"
# Policy attributes for a fact row: the current version of the policy.
POLICY = "dim_policy d ON d.policy_id = {0}.policy_id AND d.is_current"
COUNTED = (
    ("dim_policyholder", "Policyholder versions"),
    ("dim_buyer", "Buyer versions"),
    ("dim_policy", "Policy versions"),
    ("dim_credit_limit", "Credit limit versions"),
    ("fact_premium", "Premium postings"),
    ("fact_premium_layer", "Premium layers"),
    ("fact_earned_premium_month", "Earned premium, policy by month"),
    ("fact_claim", "Claim transactions"),
    ("fact_claim_lifecycle", "Claims"),
    ("fact_credit_decision", "Credit decisions"),
    ("fact_credit_exposure_month", "Buyer exposure, by month"),
    ("fact_policy_exposure_month", "Policy exposure, by month"),
)


def _rows(con, sql: str, params: list | None = None) -> list[dict]:
    cur = con.execute(sql, params or [])
    names = [col[0] for col in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def _one(con, sql: str, params: list | None = None):
    row = con.execute(sql, params or []).fetchone()
    return row[0] if row else None


def _load(work: Path, mode: str = "bulk") -> tuple[Path, list[dict], dict[str, int]]:
    """Run the closing week one day at a time. Each day gets that day's extracts and inbox files.

    The first day carries the whole year so far. ``mode`` picks how that history is loaded: in
    bulk, or one row at a time. Both give the same report, byte for byte.
    """
    book = nb.Book()
    db, data, inbox = work / "northwind.duckdb", work / "data", work / "inbox"
    runs: list[dict] = []
    staged: dict[str, int] = {}
    for day in nb.BATCH_DAYS:
        if data.exists():
            shutil.rmtree(data)
        staged = nb.write_extracts(book, data, day)
        files = nb.write_inbox(book, inbox, day)
        if mode == "bulk" and day == nb.BATCH_DAYS[0]:
            initial_load(
                db,
                data,
                day.isoformat(),
                mode="bulk",
                rules_path=NORTHWIND / "dq" / "rules.yaml",
                outbox=work / "outbox",
                notifiers=[],
            )
        result = run_daily(
            db,
            data,
            day.isoformat(),
            rules_path=NORTHWIND / "dq" / "rules.yaml",
            outbox=work / "outbox",
            inbox=inbox,
            notifiers=[],
        )
        cdc = result["claim_cdc"]
        merges = result["policyholder_changes"]
        runs.append(
            {
                "batch_id": day.isoformat(),
                "files": len(files),
                "premium_file": result["premiums"][0]["decision"],
                "cdc_applied": sum(item["applied"] for item in cdc),
                "cdc_duplicates": sum(item["duplicates"] for item in cdc),
                "cdc_stale": sum(item["stale"] for item in cdc),
                "holder_versions": sum(item["inserted"] for item in merges),
                "fact_premium_rows": result["premiums"][0].get("premium_rows", result["core_premium_rows"]),
            }
        )
    con = connect(db)
    try:
        con.execute(
            "CREATE OR REPLACE TABLE stg_premium_txn AS SELECT * FROM read_csv_auto(?, header=true, all_varchar=true)",
            [str(data / "premium_txn.csv")],
        )
        build_earned_premium(con, AS_OF)
        build_unearned(con, AS_OF)
        build_reports(con)
    finally:
        con.close()
    return db, runs, staged


def _triangle(con, currency: str) -> dict:
    """The paid-loss triangle of one currency. The module reads any table, so it gets a filtered view."""
    view = f"v_claim_{currency.lower()}"
    con.execute(
        f"CREATE OR REPLACE VIEW {view} AS SELECT c.* FROM fact_claim c JOIN {POLICY.format('c')} "
        f"WHERE d.currency_code = '{currency}'"
    )
    build_triangle(con, AS_OF, source_table=view)
    cells = _rows(con, "SELECT origin_month, dev_month, cumulative_paid FROM mart_loss_triangle ORDER BY 1, 2")
    origins = sorted({str(cell["origin_month"]) for cell in cells})
    grid = {origin: [] for origin in origins}
    for cell in cells:
        grid[str(cell["origin_month"])].append(cell["cumulative_paid"])
    return {
        "origins": origins,
        "cumulative": [grid[origin] for origin in origins],
        "factors": _rows(con, "SELECT dev_month, origins, factor FROM mart_loss_development ORDER BY 1"),
        "ultimate": _rows(
            con, "SELECT origin_month, latest_dev, paid_to_date, cdf, ultimate, ibnr FROM mart_loss_ultimate ORDER BY 1"
        ),
    }


def _currency(con, currency: str) -> dict:
    p = [currency]
    policy_f = POLICY.format("f")
    policy_c = POLICY.format("c")
    kpi = _rows(
        con,
        f"""
        SELECT
            (SELECT SUM(CAST(written_amount AS {MONEY})) FROM fact_premium WHERE currency_code = $1) AS written,
            (SELECT SUM(earned_amount) FROM fact_earned_premium_month
               WHERE currency_code = $1 AND month_end <= DATE '{AS_OF}') AS earned,
            (SELECT SUM(unearned_amount) FROM mart_unearned_premium WHERE currency_code = $1) AS unearned,
            (SELECT SUM(total_paid) FROM mart_claim_status WHERE currency_code = $1) AS paid,
            (SELECT COALESCE(SUM(latest_reserve) FILTER (WHERE status <> 'closed'), 0)
               FROM mart_claim_status WHERE currency_code = $1) AS open_reserve,
            (SELECT COUNT(*) FROM mart_claim_status WHERE currency_code = $1) AS claims,
            (SELECT COUNT(*) FROM mart_claim_status WHERE currency_code = $1 AND status <> 'closed') AS open_claims,
            (SELECT COUNT(*) FROM dim_policy WHERE is_current AND currency_code = $1 AND status = 'active') AS policies
        """,
        p,
    )[0]
    monthly = _rows(
        con,
        f"""
        WITH months AS (
            SELECT CAST(last_day(m) AS DATE) AS month_end
            FROM generate_series(DATE '2024-01-01', DATE '2024-12-01', INTERVAL 1 MONTH) AS t(m)
        ),
        w AS (
            SELECT last_day(CAST(posted_at AS DATE)) AS month_end, SUM(CAST(written_amount AS {MONEY})) AS amount
            FROM fact_premium WHERE currency_code = $1 GROUP BY 1
        ),
        e AS (
            SELECT month_end, SUM(earned_amount) AS amount
            FROM fact_earned_premium_month WHERE currency_code = $1 AND month_end <= DATE '{AS_OF}' GROUP BY 1
        ),
        c AS (
            SELECT last_day(CAST(c.txn_at AS DATE)) AS month_end, SUM(CAST(c.amount AS {MONEY})) AS amount
            FROM fact_claim c JOIN {policy_c}
            WHERE c.txn_type = 'paid' AND d.currency_code = $1 GROUP BY 1
        )
        SELECT months.month_end, COALESCE(w.amount, 0) AS written, COALESCE(e.amount, 0) AS earned,
               COALESCE(c.amount, 0) AS paid
        FROM months LEFT JOIN w USING (month_end) LEFT JOIN e USING (month_end) LEFT JOIN c USING (month_end)
        ORDER BY 1
        """,
        p,
    )
    lines = _rows(
        con,
        f"""
        WITH w AS (
            SELECT d.product_code, SUM(CAST(f.written_amount AS {MONEY})) AS written
            FROM fact_premium f JOIN {policy_f} WHERE f.currency_code = $1 GROUP BY 1
        ),
        e AS (
            SELECT d.product_code, SUM(f.earned_amount) AS earned
            FROM fact_earned_premium_month f JOIN {policy_f}
            WHERE f.currency_code = $1 AND f.month_end <= DATE '{AS_OF}' GROUP BY 1
        ),
        c AS (
            SELECT product_code, SUM(total_paid) AS paid,
                   COALESCE(SUM(latest_reserve) FILTER (WHERE status <> 'closed'), 0) AS open_reserve,
                   COUNT(*) AS claims
            FROM mart_claim_status WHERE currency_code = $1 GROUP BY 1
        ),
        n AS (
            SELECT product_code, COUNT(*) AS policies FROM dim_policy
            WHERE is_current AND currency_code = $1 GROUP BY 1
        )
        SELECT p.product_code, p.line_of_business, COALESCE(n.policies, 0) AS policies,
               COALESCE(w.written, 0) AS written, COALESCE(e.earned, 0) AS earned, COALESCE(c.paid, 0) AS paid,
               COALESCE(c.open_reserve, 0) AS open_reserve, COALESCE(c.claims, 0) AS claims
        FROM dim_product p LEFT JOIN w USING (product_code) LEFT JOIN e USING (product_code)
        LEFT JOIN c USING (product_code) LEFT JOIN n USING (product_code)
        ORDER BY 1
        """,
        p,
    )
    claims = {
        "by_status": _rows(
            con,
            "SELECT status, COUNT(*) AS claims, SUM(total_paid) AS paid, SUM(latest_reserve) AS reserve "
            "FROM mart_claim_status WHERE currency_code = $1 GROUP BY 1 ORDER BY 1",
            p,
        ),
        "days_to_first_payment": _rows(
            con,
            """
            SELECT LEAST(days_to_first_payment // 15, 5) AS bucket, COUNT(*) AS claims
            FROM mart_claim_status WHERE currency_code = $1 AND days_to_first_payment IS NOT NULL
            GROUP BY 1 ORDER BY 1
            """,
            p,
        ),
        "largest_open": _rows(
            con,
            """
            SELECT s.claim_id, s.policy_id, s.product_code, CAST(l.reported_at AS DATE) AS reported,
                   s.latest_reserve, s.total_paid
            FROM mart_claim_status s JOIN fact_claim_lifecycle l USING (claim_id)
            WHERE s.currency_code = $1 AND s.status <> 'closed'
            ORDER BY s.latest_reserve DESC, s.claim_id LIMIT 8
            """,
            p,
        ),
    }
    credit = {
        "by_grade": _rows(
            con,
            """
            SELECT risk_grade, COUNT(*) AS limits, SUM(approved_limit) AS approved, SUM(utilized_amount) AS used,
                   COUNT(*) FILTER (WHERE over_limit_flag) AS over_limit
            FROM mart_credit_watchlist WHERE currency_code = $1 GROUP BY 1
            ORDER BY CASE risk_grade WHEN 'A' THEN 1 WHEN 'BBB' THEN 2 WHEN 'BB' THEN 3 WHEN 'B' THEN 4 ELSE 5 END
            """,
            p,
        ),
        "trend": _rows(
            con,
            f"""
            SELECT month_end, COUNT(*) AS limits, SUM(CAST(approved_limit AS {MONEY})) AS approved,
                   SUM(CAST(utilized_amount AS {MONEY})) AS used, COUNT(*) FILTER (WHERE over_limit_flag) AS over_limit
            FROM fact_credit_exposure_month WHERE currency_code = $1 GROUP BY 1 ORDER BY 1
            """,
            p,
        ),
        "watchlist": _rows(
            con,
            """
            SELECT w.buyer_id, b.industry, b.country_code, w.risk_grade, w.month_end, w.approved_limit,
                   w.utilized_amount, ROUND(w.utilization_pct, 4) AS utilization_pct
            FROM mart_credit_watchlist w JOIN dim_buyer b ON b.buyer_id = w.buyer_id AND b.is_current
            WHERE w.currency_code = $1 AND w.over_limit_flag
            ORDER BY w.utilized_amount - w.approved_limit DESC, w.buyer_id, w.policyholder_id LIMIT 10
            """,
            p,
        ),
    }
    triangle = _triangle(con, currency)
    not_adj = "currency_code = $1 AND premium_id NOT LIKE 'ADJ%'"
    paid_txn = _one(
        con,
        f"SELECT COALESCE(SUM(CAST(c.amount AS {MONEY})), 0) FROM fact_claim c JOIN {policy_c} "
        "WHERE c.txn_type = 'paid' AND d.currency_code = $1",
        p,
    )
    controls = [
        {
            "name": "Claims paid: transactions = claim status mart",
            "left": paid_txn,
            "right": kpi["paid"],
            "note": "The sum of paid transactions against the per-claim totals the dashboard reads.",
        },
        {
            "name": "Claims paid: transactions = latest diagonal of the triangle",
            "left": paid_txn,
            "right": sum(row["paid_to_date"] for row in triangle["ultimate"]),
            "note": "Every payment lands in exactly one cell of the development triangle.",
        },
        {
            "name": "Written premium: billing postings = policy ledger",
            "left": _one(con, f"SELECT SUM(CAST(written_amount AS {MONEY})) FROM fact_premium WHERE {not_adj}", p),
            "right": _one(con, "SELECT SUM(amount) FROM fact_premium_layer WHERE currency_code = $1", p),
            "note": "Postings loaded to the fact table against the layers the earning engine accepted.",
        },
        {
            "name": "Earned premium: billing feed = earning engine",
            "left": _one(con, f"SELECT SUM(CAST(earned_amount AS {MONEY})) FROM fact_premium WHERE {not_adj}", p),
            "right": kpi["earned"],
            "note": "The feed rounds each month. The engine rounds the running total, so cents can differ.",
            "tolerance": "0.00001",
        },
    ]
    return {
        "kpi": kpi,
        "monthly": monthly,
        "lines": lines,
        "claims": claims,
        "credit": credit,
        "triangle": triangle,
        "controls": controls,
    }


def _controls(con, staged: dict[str, int]) -> list[dict]:
    """Row-count checks that tie the warehouse back to what was delivered. Money checks are per currency."""
    loaded = _one(con, "SELECT COUNT(*) FROM fact_premium WHERE premium_id NOT LIKE 'ADJ%'")
    rejected = _one(con, "SELECT COUNT(*) FROM error_reject WHERE source = 'premiums'")
    parked = _one(con, "SELECT COUNT(*) FROM late_arriving WHERE source = 'premium' AND status = 'open'")
    claim_rows = _one(con, "SELECT COUNT(*) FROM fact_claim")
    claim_rejects = _one(con, "SELECT COUNT(*) FROM error_reject WHERE source = 'claims'")
    overlaps = sum(
        _one(
            con,
            f"""
            SELECT COUNT(*) FROM {table} a JOIN {table} b
              ON a.{key} = b.{key} AND a.effective_from < b.effective_from
             AND b.effective_from < COALESCE(a.effective_to, TIMESTAMP '9999-12-31')
            """,
        )
        for table, key in (
            ("dim_policyholder", "policyholder_id"),
            ("dim_buyer", "buyer_id"),
            ("dim_policy", "policy_id"),
            ("dim_credit_limit", "limit_id"),
        )
    )
    return [
        {
            "name": "Premium rows delivered = loaded + rejected + parked",
            "left": staged["premiums"],
            "right": loaded + rejected + parked,
            "note": f"{loaded:,} loaded, {rejected} rejected, {parked} parked until the policy starts.",
        },
        {
            "name": "Claim rows delivered = loaded + rejected",
            "left": staged["claims"],
            "right": claim_rows + claim_rejects,
            "note": f"{claim_rows:,} loaded, {claim_rejects} rejected for a bad type or an unknown policy.",
        },
        {
            "name": "History tables: versions of one key never overlap",
            "left": overlaps,
            "right": 0,
            "note": "Checked on policyholders, buyers, policies and credit limits.",
        },
    ]


@cache
def _pack(mode: str = "bulk") -> dict:
    with tempfile.TemporaryDirectory(prefix="northwind-report-") as tmp:
        db, runs, staged = _load(Path(tmp), mode)
        con = connect(db)
        try:
            currencies = [row[0] for row in con.execute("SELECT currency_code FROM dim_currency ORDER BY 1").fetchall()]
            health = {row["batch_id"]: row for row in _rows(con, "SELECT * FROM mart_load_health ORDER BY batch_id")}
            for run in runs:
                core = health[run["batch_id"]]
                extra = health.get(f"{run['batch_id']}-premiums-1", {})
                run["steps_succeeded"] = core["steps_succeeded"] + extra.get("steps_succeeded", 0)
                run["steps_failed"] = core["steps_failed"] + extra.get("steps_failed", 0)
                for name in ("dq_rules", "dq_block_failures", "dq_warn_failures"):
                    run[name] = core[name]
                run["drift_warned"] = core["drift_warned"]
                run["drift_blocked"] = core["drift_blocked"]
            return {
                "as_of": AS_OF,
                "seed": nb.SEED,
                "currencies": currencies,
                "by_currency": {currency: _currency(con, currency) for currency in currencies},
                "runs": runs,
                "delivered": staged,
                "tables": [
                    {"table": table, "label": label, "rows": _one(con, f"SELECT COUNT(*) FROM {table}")}
                    for table, label in COUNTED
                ],
                "held_back": _rows(
                    con,
                    "SELECT source, rule_id, COUNT(*) AS records FROM error_reject WHERE status = 'open' "
                    "GROUP BY 1, 2 ORDER BY 1, 2",
                )
                + [
                    {
                        "source": "premiums",
                        "rule_id": "policy_not_effective_yet",
                        "records": _one(con, "SELECT COUNT(*) FROM late_arriving WHERE status = 'open'"),
                    }
                ],
                "dq_warnings": _rows(
                    con,
                    "SELECT rule_id, table_name, failure_count AS failed_rows FROM dq_result "
                    "WHERE batch_id = ? AND NOT passed ORDER BY 1",
                    [AS_OF],
                ),
                "controls": _controls(con, staged),
                "initial_load": json.loads(BENCH.read_text(encoding="utf-8")),
            }
        finally:
            con.close()


def build(mode: str = "bulk") -> tuple[str, str]:
    """Return the report JSON text and the page HTML."""
    report = _pack(mode)
    data = json.dumps(report, indent=1, default=str, sort_keys=True) + "\n"
    inline = json.dumps(report, default=str, sort_keys=True, separators=(",", ":")).replace("</", "<\\/")
    html = shared.fill(TEMPLATE.read_text(encoding="utf-8"), "report")
    return data, html.replace("__DATA__", inline)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed report is stale")
    parser.add_argument(
        "--initial-load",
        choices=MODES,
        default="bulk",
        help="how the first day's history is loaded. The report is the same either way.",
    )
    args = parser.parse_args(argv)
    data, html = build(args.initial_load)
    if args.check:
        stale = [
            str(path.relative_to(ROOT))
            for path, text in ((OUT_JSON, data), (OUT_HTML, html))
            if not path.is_file() or path.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("stale: " + ", ".join(stale) + ". Run: uv run python scripts/build_report.py")
            return 1
        print("report: current")
        return 0
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(data, encoding="utf-8")
    OUT_HTML.write_text(html, encoding="utf-8")
    print(f"wrote {OUT_JSON.relative_to(ROOT)} and {OUT_HTML.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
