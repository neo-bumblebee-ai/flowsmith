from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_claims, load_premiums
from warehouse.quality import (
    blocking_failures,
    load_rules,
    run_rules,
    validate_row,
    write_dq_results,
)
from warehouse.snapshots import build_snapshots
from warehouse.sqlutil import connect
from warehouse.staging import stage_all


def test_clean_warehouse_has_no_blocking_rules(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    con = connect(tmp_path / "dq.duckdb")
    stage_all(con, data_dir)
    build_dimensions(con)
    load_premiums(con, "batch-1")
    load_claims(con, "batch-1")
    build_snapshots(con, "batch-1")
    rules = load_rules(rules_path)
    results = run_rules(con, rules)
    write_dq_results(con, results, "batch-1")
    assert blocking_failures(results) == []
    stored = con.execute("SELECT COUNT(*) FROM dq_result WHERE batch_id = 'batch-1'").fetchone()
    assert stored is not None and stored[0] == len(results)
    warned = [row for row in results if row["severity"] == "warn" and not row["passed"]]
    assert any(row["rule_id"] == "exposure_over_limit_flagged" for row in warned)
    con.close()


def test_overlapping_scd2_and_exposure_rules_fire(tmp_path: Path, rules_path: Path) -> None:
    con = connect(tmp_path / "bad.duckdb")
    con.execute(
        """
        CREATE TABLE dim_policyholder (
            policyholder_sk BIGINT,
            policyholder_id VARCHAR,
            name VARCHAR,
            country_code VARCHAR,
            effective_from TIMESTAMP,
            effective_to TIMESTAMP,
            is_current BOOLEAN
        )
        """
    )
    con.execute(
        """
        INSERT INTO dim_policyholder VALUES
        (1, 'PH001', 'Ada Meridian', 'US', TIMESTAMP '2024-01-01', NULL, TRUE),
        (2, 'PH001', 'Ada Meridian', 'GB', TIMESTAMP '2024-03-01', NULL, TRUE)
        """
    )
    con.execute(
        """
        CREATE TABLE fact_credit_exposure_month (
            month_end DATE,
            policyholder_id VARCHAR,
            buyer_id VARCHAR,
            approved_limit DOUBLE,
            utilized_amount DOUBLE,
            over_limit_flag BOOLEAN,
            buyer_sk BIGINT
        )
        """
    )
    con.execute(
        """
        INSERT INTO fact_credit_exposure_month VALUES
        (DATE '2024-08-31', 'PH001', 'BY001', 100, 150, FALSE, NULL)
        """
    )
    rules = load_rules(rules_path)
    results = run_rules(con, rules)
    blocked = {row["rule_id"] for row in blocking_failures(results)}
    assert "policyholder_no_overlap" in blocked
    assert "exposure_within_limit" in blocked
    con.close()


def test_row_rules_match_the_yaml(rules_path: Path) -> None:
    rules = load_rules(rules_path)["events"]["exposure"]["rules"]
    bad = {
        "buyer_id": "BY009",
        "approved_limit": 100,
        "utilized_amount": 500,
        "over_limit_flag": False,
    }
    problems = validate_row(bad, rules)
    assert any(rule_id == "exposure_within_limit" for rule_id, _ in problems)
    allowed = dict(bad, over_limit_flag=True)
    assert validate_row(allowed, rules) == []
