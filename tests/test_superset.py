"""Superset must show what the warehouse report shows. Runs without Docker."""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy" / "superset"))

import bundle  # noqa: E402
import marts  # noqa: E402

URI = "postgresql+psycopg2://northwind:XXXXXXXXXX@postgres:5432/northwind"


def _dicts(table: dict, currency: str) -> list[dict]:
    rows = [dict(zip(table["columns"], row, strict=True)) for row in table["rows"]]
    return [row for row in rows if row["currency_code"] == currency]


@pytest.fixture(scope="module")
def tables(tmp_path_factory) -> dict:
    return marts.extract(tmp_path_factory.mktemp("superset"))


@pytest.fixture(scope="module")
def specs(tables) -> list[dict]:
    loaded = [
        yaml.safe_load((ROOT / "deploy" / "superset" / f"{name}.yaml").read_text(encoding="utf-8"))
        for name in ("warehouse", "credit_risk_live")
    ]
    assert set(loaded[0]["tables"]) == set(tables)
    for name, item in loaded[0]["tables"].items():
        item["columns"] = tables[name]["columns"]
    return loaded


def _total(table: dict, column: str, currency: str) -> Decimal:
    return sum((Decimal(row[column]) for row in _dicts(table, currency)), Decimal(0))


def test_totals_match_the_warehouse_report(tables) -> None:
    """Joining clients, brokers and buyers on must not drop or double a single row."""
    report = json.loads((ROOT / "docs" / "report" / "data.json").read_text(encoding="utf-8"))
    checks = {
        "policy": {
            "written_amount": "written",
            "earned_amount": "earned",
            "unearned_amount": "unearned",
            "paid_amount": "paid",
            "open_reserve": "open_reserve",
            "claims": "claims",
        },
        "policy_month": {
            "written_amount": "written",
            "earned_amount": "earned",
            "paid_amount": "paid",
            "reserve_change": "open_reserve",
        },
        "claim": {"paid_amount": "paid", "open_reserve": "open_reserve"},
    }
    for currency in report["currencies"]:
        kpi = report["by_currency"][currency]["kpi"]
        for name, columns in checks.items():
            for column, key in columns.items():
                assert _total(tables[name], column, currency) == Decimal(kpi[key]), (name, column, currency)


def test_triangle_and_credit_match_the_warehouse_report(tables) -> None:
    report = json.loads((ROOT / "docs" / "report" / "data.json").read_text(encoding="utf-8"))
    for currency in report["currencies"]:
        page = report["by_currency"][currency]
        cells: dict[tuple[str, int], Decimal] = {}
        for row in _dicts(tables["claim_development"], currency):
            key = (row["origin_month"], row["dev_month"])
            cells[key] = cells.get(key, Decimal(0)) + row["cumulative_paid"]
        expected = {
            (origin[:7], dev): Decimal(paid)
            for origin, line in zip(page["triangle"]["origins"], page["triangle"]["cumulative"], strict=True)
            for dev, paid in enumerate(line)
        }
        # An origin month with no claims has a row of zeros on the page and no rows here.
        assert {key: value for key, value in cells.items() if value} == {k: v for k, v in expected.items() if v}
        latest = [row for row in _dicts(tables["credit_exposure"], currency) if row["is_latest"]]
        grades = page["credit"]["by_grade"]
        assert len(latest) == sum(item["limits"] for item in grades)
        assert sum(row["utilized_amount"] for row in latest) == sum(Decimal(item["used"]) for item in grades)
        assert sum(row["over_limit_flag"] for row in latest) == sum(item["over_limit"] for item in grades)


def _values(table: dict, column: str) -> set:
    at = list(table["columns"]).index(column)
    return {row[at] for row in table["rows"]}


def test_clicks_reach_the_charts_beside_them(tables) -> None:
    """A click filters by column name, so neighbouring tables must share the name and its values."""
    assert _values(tables["claim_development"], "origin_month") == _values(tables["claim"], "origin_month")
    assert _values(tables["credit_decision"], "grade_rank") <= _values(tables["credit_exposure"], "grade_rank")
    assert _values(tables["credit_exposure"], "grade_rank") == {"1. A", "2. BBB", "3. BB", "4. B", "5. CCC"}


def test_charts_use_real_columns_and_metrics(specs) -> None:
    for spec in specs:
        rows = [row for tab in spec["tabs"].values() for row in tab]
        placed = [name for row in rows for name in row["charts"]]
        assert sorted(placed) == sorted(spec["charts"])
        assert all(sum(row["charts"].values()) == 12 for row in rows)
        for name, chart in spec["charts"].items():
            table = spec["tables"][chart["table"]]
            query = bundle.chart_query(chart, table)
            assert set(query["columns"]) <= set(table["columns"]), name
            assert set(query["metrics"]) <= set(table["metrics"]), name


def test_metric_formulas_are_whole(specs) -> None:
    """An unquoted comma in YAML once cut a formula short."""
    for spec in specs:
        for table in spec["tables"].values():
            for metric in table["metrics"].values():
                assert set(metric) == {"label", "sql", "format"}
                assert metric["sql"].count("(") == metric["sql"].count(")")


def test_money_charts_sit_behind_one_required_currency(specs) -> None:
    spec = specs[0]
    filters = {item.get("name"): item for item in bundle._dashboard(spec)["metadata"]["native_filter_configuration"]}
    currency = filters["Currency"]
    assert currency["controlValues"]["enableEmptyFilter"] is True
    assert currency["controlValues"]["multiSelect"] is False
    without = {
        chart["table"]
        for number, chart in enumerate(spec["charts"].values(), start=1)
        if number in currency["scope"]["excluded"]
    }
    # Row counts and control totals only. No money chart escapes the currency filter.
    assert without == {"load_health", "rejected_record", "reconciliation"}


def test_filters_reach_the_charts_that_have_the_column(specs) -> None:
    spec = specs[0]
    for item in bundle._dashboard(spec)["metadata"]["native_filter_configuration"]:
        if item["type"] == "DIVIDER":
            continue
        assert len(item["scope"]["excluded"]) < len(spec["charts"]), item["name"]
        for parent in item["cascadeParentIds"]:
            assert parent in {bundle.filter_id(spec, other["name"]) for other in spec["filters"] if "name" in other}


def test_bundle_is_stable_and_references_resolve(specs) -> None:
    for spec in specs:
        with zipfile.ZipFile(io.BytesIO(bundle.build(spec, URI))) as archive:
            files = {name: yaml.safe_load(archive.read(name)) for name in archive.namelist()}
        again = bundle.build(spec, URI)
        with zipfile.ZipFile(io.BytesIO(again)) as archive:
            assert files == {name: yaml.safe_load(archive.read(name)) for name in archive.namelist()}
        datasets = {item["uuid"] for path, item in files.items() if "/datasets/" in path}
        charts = {item["uuid"]: item for path, item in files.items() if "/charts/" in path}
        assert all(item["dataset_uuid"] in datasets for item in charts.values())
        dashboard = files[f"bundle/dashboards/{spec['slug']}.yaml"]
        placed = {item["meta"]["uuid"] for item in dashboard["position"].values() if str(item).find("chartId") > 0}
        assert placed == set(charts)


@pytest.mark.parametrize(
    ("name", "blocked"),
    [
        ("query_to_xml", True),
        ("query_to_xml_and_xmlschema", True),
        ("cursor_to_xml", True),
        ("database_to_xmlschema", True),
        ("pg_sleep_for", True),
        ("pg_try_advisory_lock", True),
        ("ts_stat", True),
        ("count", False),
        ("to_char", False),
        ("date_trunc", False),
    ],
)
def test_visitors_cannot_call_functions_that_run_sql(name: str, blocked: bool) -> None:
    assert bool(re.search(marts.BLOCKED_FUNCTIONS, name)) is blocked


def test_split_bars_are_sorted_and_grades_run_best_to_worst(specs) -> None:
    """Superset ignores a metric name as the sort of a split bar, and then keeps the query's order."""
    spec = specs[0]

    def params(name: str) -> dict:
        chart = spec["charts"][name]
        return bundle.chart_params(chart, spec["tables"][chart["table"]])

    brokers = params("Premium by broker and line")
    assert (brokers["x_axis_sort"], brokers["x_axis_sort_asc"]) == ("sum", True)  # largest on top
    assert params("Premium by size of policy")["x_axis_sort"] == "name"
    grades = params("Limit used by industry and grade")
    assert (grades["sort_series_type"], grades["sort_series_ascending"]) == ("name", True)
    assert {"1. A", "2. BBB", "3. BB", "4. B", "5. CCC"} <= set(spec["colors"])
