from __future__ import annotations

from pathlib import Path

import pytest
from warehouse.sqlutil import connect
from warehouse.staging import check_schema, stage_all, stage_file


def test_stage_all_counts_known_extracts(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "stage.duckdb")
    counts = stage_all(con, data_dir)
    assert counts["policyholders"] == 5
    assert counts["buyers"] == 5
    assert counts["premiums"] == 5
    assert counts["credit_decisions"] == 4
    con.close()


def test_missing_column_is_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "premiums.csv"
    bad.write_text("premium_id,policy_id\nPRM1,POL1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        check_schema("premiums", bad)
    con = connect(tmp_path / "bad.duckdb")
    with pytest.raises(ValueError, match="missing columns"):
        stage_file(con, "premiums", bad)
    con.close()


def test_replace_is_the_default_and_append_adds_rows(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "modes.duckdb")
    assert stage_file(con, "policies", data_dir / "policies.csv") == 4
    assert stage_file(con, "policies", data_dir / "policies.csv") == 4
    assert stage_file(con, "policies", data_dir / "policies_late.csv", mode="append") == 5
    assert stage_file(con, "premiums", data_dir / "premiums_bad.csv", staging_name="stg_incoming_premium") == 3
    assert con.execute("SELECT COUNT(*) FROM stg_policies").fetchone() == (5,)
    con.close()
