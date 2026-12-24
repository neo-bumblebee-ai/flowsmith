"""Superset must show what the warehouse report shows. Runs without Docker."""

from __future__ import annotations

import io
import json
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
    names = list(table["columns"])
    value, key = names.index(column), names.index("currency_code")
    return sum((Decimal(row[value]) for row in table["rows"] if row[key] == currency), Decimal(0))


def test_totals_match_the_warehouse_report(tables) -> None:
    report = json.loads((ROOT / "docs" / "report" / "data.json").read_text(encoding="utf-8"))
    for currency in report["currencies"]:
        kpi = report["by_currency"][currency]["kpi"]
        for name in ("line_performance", "month_performance"):
            for column, key in (("written_amount", "written"), ("earned_amount", "earned"), ("paid_amount", "paid")):
                assert _total(tables[name], column, currency) == Decimal(kpi[key]), (name, column, currency)
        line = tables["line_performance"]
        assert _total(line, "open_reserve", currency) == Decimal(kpi["open_reserve"])
        assert _total(line, "open_claims", currency) == kpi["open_claims"]
        assert _total(line, "claims", currency) == kpi["claims"]


def test_charts_use_real_columns_and_metrics(specs) -> None:
    for spec in specs:
        placed = [name for row in spec["layout"] for name in row["charts"]]
        assert sorted(placed) == sorted(spec["charts"])
        assert all(sum(row["charts"].values()) == 12 for row in spec["layout"])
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
    for name, chart in spec["charts"].items():
        if not chart.get("unfiltered"):
            assert "currency_code" in spec["tables"][chart["table"]]["columns"], name
    control = bundle._dashboard(spec)["metadata"]["native_filter_configuration"][0]["controlValues"]
    assert control["enableEmptyFilter"] is True and control["multiSelect"] is False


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
