from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_premiums
from warehouse.incremental import (
    advance_watermark,
    is_after_watermark,
    park_late,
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


def test_watermark_moves_forward_only_and_per_source(tmp_path: Path) -> None:
    con = connect(tmp_path / "wm.duckdb")
    assert advance_watermark(con, "premiums", "2024-03-01", "b1") == "2024-03-01"
    assert advance_watermark(con, "claims", "2024-01-01", "b1") == "2024-01-01"
    assert advance_watermark(con, "premiums", None, "b2") == "2024-03-01"
    assert advance_watermark(con, "premiums", "2024-02-01", "b2") == "2024-03-01"
    assert advance_watermark(con, "premiums", "2024-05-01", "b3") == "2024-05-01"
    stored = con.execute("SELECT source, CAST(watermark AS VARCHAR) FROM load_watermark ORDER BY source").fetchall()
    assert stored == [("claims", "2024-01-01"), ("premiums", "2024-05-01")]
    con.close()


def test_parking_replaces_only_the_same_open_record(tmp_path: Path) -> None:
    con = connect(tmp_path / "park.duckdb")

    def park(key: str, source: str, batch: str) -> None:
        park_late(con, record_key=key, source=source, payload={"k": key}, reason="waiting", batch_id=batch)

    park("A", "premium", "b1")
    park("A", "claim", "b1")
    park("B", "premium", "b1")
    park("A", "premium", "b2")
    rows = con.execute(
        "SELECT record_key, source, batch_id, status FROM late_arriving ORDER BY record_key, source"
    ).fetchall()
    assert rows == [
        ("A", "claim", "b1", "open"),
        ("A", "premium", "b2", "open"),
        ("B", "premium", "b1", "open"),
    ]
    # A resolved row is history. Parking the same key again adds a new open row beside it.
    con.execute("UPDATE late_arriving SET status = 'resolved' WHERE record_key = 'B'")
    park("B", "premium", "b3")
    statuses = con.execute("SELECT status FROM late_arriving WHERE record_key = 'B' ORDER BY status").fetchall()
    assert statuses == [("open",), ("resolved",)]
    con.close()


def test_resolving_leaves_other_parked_rows_open(tmp_path: Path, extended_data) -> None:
    data = extended_data({"premiums.csv": ["PRM030,POL777,2024-10-05,10,0,USD"]})
    con = connect(tmp_path / "late2.duckdb")
    stage_all(con, data)
    build_dimensions(con)
    assert load_premiums(con, "batch-1")["late"] == 2
    park_late(con, record_key="PRM008", source="claim", payload={}, reason="other source", batch_id="batch-1")
    stage_file(con, "policies", data / "policies_late.csv", mode="append")
    build_dimensions(con)
    assert resolve_late_premiums(con, "batch-late") == 1
    rows = con.execute("SELECT record_key, source, status FROM late_arriving ORDER BY record_key, source").fetchall()
    assert rows == [
        ("PRM008", "claim", "open"),
        ("PRM008", "premium", "resolved"),
        ("PRM030", "premium", "open"),
    ]
    con.close()
