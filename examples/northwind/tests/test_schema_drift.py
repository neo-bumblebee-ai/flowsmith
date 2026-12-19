from __future__ import annotations

from pathlib import Path

import pytest
from warehouse.schema_drift import SchemaBlocked, decide, detect_drift, load_with_drift
from warehouse.sqlutil import connect

EXPECTED = {
    "premium_id": "VARCHAR",
    "policy_id": "VARCHAR",
    "posted_at": "DATE",
    "written_amount": "DECIMAL(18,2)",
    "earned_amount": "DECIMAL(18,2)",
    "currency_code": "VARCHAR",
}
REQUIRED = {"premium_id", "policy_id", "posted_at", "written_amount"}


def _con(tmp_path: Path):
    return connect(tmp_path / "drift.duckdb")


def test_detects_each_kind_of_drift(tmp_path: Path, data_dir: Path) -> None:
    con = _con(tmp_path)
    added = detect_drift(con, data_dir / "premiums_drift_added.csv", EXPECTED)
    assert added.added == ["channel"] and added.missing == [] and not added.reordered
    reordered = detect_drift(con, data_dir / "premiums_drift_reordered.csv", EXPECTED)
    assert reordered.reordered and reordered.added == [] and reordered.missing == []
    missing = detect_drift(con, data_dir / "premiums_drift_missing_optional.csv", EXPECTED)
    assert missing.missing == ["earned_amount"]
    types = detect_drift(con, data_dir / "premiums_drift_types.csv", EXPECTED)
    assert types.bad_types == {"written_amount": 1}
    con.close()


def test_policy_decisions(tmp_path: Path, data_dir: Path) -> None:
    con = _con(tmp_path)

    def decision(name: str) -> str:
        return decide(detect_drift(con, data_dir / name, EXPECTED), required=REQUIRED)

    assert decision("premiums_drift_reordered.csv") == "accept"
    assert decision("premiums_drift_added.csv") == "warn"
    assert decision("premiums_drift_missing_optional.csv") == "warn"
    assert decision("premiums_drift_missing_required.csv") == "block"
    assert decision("premiums_drift_types.csv") == "block"
    con.close()


def test_load_keeps_expected_columns_and_logs(tmp_path: Path, data_dir: Path) -> None:
    con = _con(tmp_path)
    result = load_with_drift(
        con, "stg_premiums", data_dir / "premiums_drift_added.csv", EXPECTED, required=REQUIRED, batch_id="B1"
    )
    assert result == {"decision": "warn", "rows": 3}
    columns = [row[0] for row in con.execute("DESCRIBE stg_premiums").fetchall()]
    assert columns == list(EXPECTED)
    log = con.execute("SELECT decision, added, reordered FROM dq_schema_drift WHERE batch_id = 'B1'").fetchall()
    assert log == [("warn", "channel", False)]
    load_with_drift(
        con,
        "stg_premiums_b",
        data_dir / "premiums_drift_missing_optional.csv",
        EXPECTED,
        required=REQUIRED,
        batch_id="B2",
    )
    nulls = con.execute("SELECT COUNT(*) FROM stg_premiums_b WHERE earned_amount IS NULL").fetchone()
    assert nulls == (3,)
    con.close()


def test_blocked_load_raises_leaves_table_and_is_logged(tmp_path: Path, data_dir: Path) -> None:
    con = _con(tmp_path)
    load_with_drift(
        con, "stg_premiums", data_dir / "premiums_drift_reordered.csv", EXPECTED, required=REQUIRED, batch_id="B1"
    )
    with pytest.raises(SchemaBlocked):
        load_with_drift(
            con, "stg_premiums", data_dir / "premiums_drift_types.csv", EXPECTED, required=REQUIRED, batch_id="B2"
        )
    assert con.execute("SELECT COUNT(*) FROM stg_premiums").fetchone() == (3,)
    assert con.execute("SELECT decision FROM dq_schema_drift WHERE batch_id = 'B2'").fetchall() == [("block",)]
    con.close()
