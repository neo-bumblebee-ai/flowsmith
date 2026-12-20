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


def _problem_ids(row: dict, rule: dict) -> list[str]:
    return [rule_id for rule_id, _ in validate_row(row, [rule])]


def test_row_rules_handle_missing_values_and_bounds() -> None:
    not_null = {"id": "nn", "type": "not_null", "column": "buyer_id", "severity": "block"}
    assert _problem_ids({"buyer_id": None}, not_null) == ["nn"]
    assert _problem_ids({"buyer_id": ""}, not_null) == ["nn"]
    assert _problem_ids({}, not_null) == ["nn"]
    assert _problem_ids({"buyer_id": "BY001"}, not_null) == []

    both = {"id": "rng", "type": "range", "column": "amount", "min": 0, "max": 100, "severity": "block"}
    assert _problem_ids({"amount": None}, both) == []
    assert _problem_ids({"amount": ""}, both) == []
    assert _problem_ids({"amount": 0}, both) == []
    assert _problem_ids({"amount": 100}, both) == []
    assert _problem_ids({"amount": "50"}, both) == []
    assert _problem_ids({"amount": -1}, both) == ["rng"]
    assert _problem_ids({"amount": 101}, both) == ["rng"]
    only_max = {"id": "top", "type": "range", "column": "amount", "max": 10, "severity": "block"}
    assert _problem_ids({"amount": -5}, only_max) == []
    assert _problem_ids({"amount": 11}, only_max) == ["top"]
    only_min = {"id": "floor", "type": "range", "column": "amount", "min": 10, "severity": "block"}
    assert _problem_ids({"amount": 500}, only_min) == []
    assert _problem_ids({"amount": 9}, only_min) == ["floor"]


def test_row_compare_rules_cover_every_operator() -> None:
    def failed(op: str, left: float, right: float) -> bool:
        rule = {"id": "cmp", "type": "compare", "left": "a", "op": op, "right": "b", "severity": "block"}
        return _problem_ids({"a": left, "b": right}, rule) == ["cmp"]

    # (operator, left, right, expected to fail)
    cases = [
        ("<=", 5, 5, False),
        ("<=", 4, 5, False),
        ("<=", 6, 5, True),
        ("<", 4, 5, False),
        ("<", 5, 5, True),
        ("<", 6, 5, True),
        (">=", 5, 5, False),
        (">=", 6, 5, False),
        (">=", 4, 5, True),
        (">", 6, 5, False),
        (">", 5, 5, True),
        (">", 4, 5, True),
        ("=", 5, 5, False),
        ("=", 4, 5, True),
        ("=", 6, 5, True),
    ]
    for op, left, right, expected in cases:
        assert failed(op, left, right) is expected, (op, left, right)


def test_table_rules_count_orphans_duplicates_and_stale_rows(tmp_path: Path) -> None:
    con = connect(tmp_path / "rules.duckdb")
    con.execute("CREATE TABLE dim_thing (thing_id VARCHAR)")
    con.execute("INSERT INTO dim_thing VALUES ('A'), ('B')")
    con.execute("CREATE TABLE fact_thing (row_id VARCHAR, thing_id VARCHAR, seen_at DATE)")
    con.execute(
        """
        INSERT INTO fact_thing VALUES
        ('R1', 'A', DATE '2024-03-01'),
        ('R2', 'Z', DATE '2024-12-01'),
        ('R3', NULL, DATE '2024-12-01'),
        ('R3', 'B', DATE '2024-12-01')
        """
    )
    rules = {
        "as_of": "2025-06-30",
        "tables": {
            "fact_thing": {
                "grain": ["row_id"],
                "rules": [
                    {
                        "id": "thing_fk",
                        "type": "foreign_key",
                        "column": "thing_id",
                        "ref_table": "dim_thing",
                        "ref_column": "thing_id",
                        "severity": "block",
                    },
                    {
                        "id": "thing_fresh",
                        "type": "freshness",
                        "column": "seen_at",
                        "max_age_days": 400,
                        "severity": "warn",
                    },
                ],
            },
            "fact_absent": {"grain": ["row_id"], "rules": []},
        },
    }
    results = run_rules(con, rules)
    by_id = {row["rule_id"]: row for row in results}
    assert {row["table_name"] for row in results} == {"fact_thing"}
    assert (by_id["thing_fk"]["passed"], by_id["thing_fk"]["failure_count"]) == (False, 1)
    # 2024-03-01 is 486 days before the as_of in the rules, so one row is stale.
    assert (by_id["thing_fresh"]["passed"], by_id["thing_fresh"]["failure_count"]) == (False, 1)
    grain = [row for row in results if row["rule_id"] not in {"thing_fk", "thing_fresh"}]
    assert len(grain) == 1
    assert (grain[0]["severity"], grain[0]["passed"]) == ("block", False)
    assert {row["rule_id"] for row in blocking_failures(results)} == {"thing_fk", grain[0]["rule_id"]}

    # The as_of argument wins over the rules file: 305 days before 2024-12-31 is fresh.
    earlier = {row["rule_id"]: row for row in run_rules(con, rules, as_of="2024-12-31")}
    assert earlier["thing_fresh"]["passed"] is True
    # With no as_of anywhere, the default is 2024-12-31.
    del rules["as_of"]
    default = {row["rule_id"]: row for row in run_rules(con, rules)}
    assert default["thing_fresh"]["passed"] is True
    con.close()
