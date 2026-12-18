from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_premiums
from warehouse.incremental import (
    advance_watermark,
    is_after_watermark,
    resolve_late_premiums,
)
from warehouse.sqlutil import connect
from warehouse.staging import stage_all, stage_file


def test_watermark_is_exclusive() -> None:
    assert is_after_watermark("2024-03-01", None) is True
    assert is_after_watermark("2024-03-01", "2024-03-01") is False
    assert is_after_watermark("2024-04-01", "2024-03-01") is True


def test_late_policy_resolves_once(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "late.duckdb")
    stage_all(con, data_dir)
    build_dimensions(con)
    stats = load_premiums(con, "batch-1")
    assert stats["late"] == 1
    advance_watermark(con, "premiums", str(stats["max_posted_at"]), "batch-1")
    stage_file(con, "policies", data_dir / "policies_late.csv", mode="append")
    build_dimensions(con)
    assert resolve_late_premiums(con, "batch-late") == 1
    assert resolve_late_premiums(con, "batch-late") == 0
    rows = con.execute("SELECT COUNT(*) FROM fact_premium WHERE premium_id = 'PRM008'").fetchone()
    status = con.execute("SELECT status FROM late_arriving WHERE record_key = 'PRM008'").fetchone()
    assert rows == (1,)
    assert status == ("resolved",)
    again = load_premiums(con, "batch-2", watermark="2024-10-01")
    assert again["loaded"] == 0
    con.close()
