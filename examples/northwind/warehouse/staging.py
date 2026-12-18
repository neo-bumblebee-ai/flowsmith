"""Stage CSV extracts into all-varchar tables and check required columns."""

from __future__ import annotations

from pathlib import Path

import duckdb

from warehouse.sqlutil import ident, table_exists

SCHEMAS: dict[str, list[str]] = {
    "policyholders": ["policyholder_id", "name", "country_code", "updated_at"],
    "buyers": ["buyer_id", "legal_name", "country_code", "industry", "risk_grade", "updated_at"],
    "credit_limits": [
        "limit_id",
        "buyer_id",
        "policyholder_id",
        "approved_amount",
        "currency_code",
        "updated_at",
    ],
    "policies": [
        "policy_id",
        "policyholder_id",
        "product_code",
        "broker_id",
        "currency_code",
        "status",
        "inception_date",
        "updated_at",
    ],
    "products": ["product_code", "line_of_business"],
    "brokers": ["broker_id", "name", "country_code"],
    "countries": ["country_code", "name", "region"],
    "currencies": ["currency_code", "name"],
    "premiums": [
        "premium_id",
        "policy_id",
        "posted_at",
        "written_amount",
        "earned_amount",
        "currency_code",
    ],
    "claims": ["claim_txn_id", "claim_id", "policy_id", "txn_type", "amount", "txn_at"],
    "credit_decisions": [
        "decision_id",
        "buyer_id",
        "policyholder_id",
        "requested_amount",
        "approved_amount",
        "decision_type",
        "decision_date",
        "reason",
    ],
    "exposure_month": [
        "month_end",
        "policyholder_id",
        "buyer_id",
        "policy_id",
        "approved_limit",
        "utilized_amount",
        "currency_code",
        "over_limit_flag",
    ],
}


def _header(csv_path: Path) -> list[str]:
    first = csv_path.read_text(encoding="utf-8").splitlines()[0]
    return [part.strip() for part in first.split(",")]


def check_schema(table: str, csv_path: Path) -> list[str]:
    """Return required columns or raise ValueError listing the ones that are missing."""
    required = SCHEMAS[table]
    present = _header(csv_path)
    missing = [column for column in required if column not in present]
    if missing:
        raise ValueError(f"missing columns: {', '.join(missing)}")
    return required


def stage_file(
    con: duckdb.DuckDBPyConnection,
    table: str,
    csv_path: Path,
    *,
    mode: str = "replace",
    staging_name: str | None = None,
) -> int:
    """Load one CSV into ``stg_<table>`` (or ``staging_name``) after a schema check."""
    check_schema(table, csv_path)
    target = ident(staging_name or f"stg_{table}")
    source_sql = "SELECT * FROM read_csv_auto(?, header=true, all_varchar=true)"
    if mode == "append" and table_exists(con, target):
        con.execute(f"INSERT INTO {target} {source_sql}", [str(csv_path)])
    elif mode == "replace":
        con.execute(f"CREATE OR REPLACE TABLE {target} AS {source_sql}", [str(csv_path)])
    else:
        raise ValueError(f"unknown stage mode: {mode}")
    count = con.execute(f"SELECT COUNT(*) FROM {target}").fetchone()
    return int(count[0]) if count else 0


def stage_all(con: duckdb.DuckDBPyConnection, data_dir: Path) -> dict[str, int]:
    """Stage every known extract that is present in ``data_dir``."""
    counts: dict[str, int] = {}
    for name in SCHEMAS:
        path = data_dir / f"{name}.csv"
        if path.exists():
            counts[name] = stage_file(con, name, path)
    return counts
