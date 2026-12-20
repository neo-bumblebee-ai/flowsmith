from __future__ import annotations

from pathlib import Path

from warehouse.cdc import apply_cdc
from warehouse.sqlutil import connect


def _load(con, data_dir: Path, name: str) -> None:
    con.execute(
        f"CREATE OR REPLACE TABLE stg_claim_cdc AS "
        f"SELECT * FROM read_csv_auto('{data_dir / name}', header=true, all_varchar=true)"
    )


def _state(con):
    return con.execute(
        "SELECT claim_id, status, CAST(amount AS INTEGER), last_seq, is_deleted "
        "FROM fact_claim_current ORDER BY claim_id"
    ).fetchall()


def test_first_batch_dedupes_orders_and_deletes(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "cdc.duckdb")
    _load(con, data_dir, "claim_cdc_1.csv")
    counts = apply_cdc(con, "B1")
    assert counts == {"applied": 4, "duplicates": 1, "stale": 0, "deleted": 1}
    assert _state(con) == [
        ("CLM010", "reserved", 4200, 3, False),
        ("CLM011", "open", 900, 1, False),
        ("CLM012", "open", 100, 2, True),
    ]
    con.close()


def test_second_batch_ignores_stale_and_replayed_events_and_reinstates(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "cdc.duckdb")
    _load(con, data_dir, "claim_cdc_1.csv")
    apply_cdc(con, "B1")
    _load(con, data_dir, "claim_cdc_2.csv")
    counts = apply_cdc(con, "B2")
    assert counts == {"applied": 2, "duplicates": 1, "stale": 1, "deleted": 0}
    assert _state(con) == [
        ("CLM010", "reserved", 4200, 3, False),
        ("CLM011", "paid", 900, 2, False),
        ("CLM012", "open", 150, 3, False),
    ]
    con.close()


def test_replaying_a_batch_changes_nothing(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "cdc.duckdb")
    _load(con, data_dir, "claim_cdc_1.csv")
    apply_cdc(con, "B1")
    before = _state(con)
    again = apply_cdc(con, "B1b")
    assert again["applied"] == 0 and again["deleted"] == 0
    assert _state(con) == before
    logged = con.execute("SELECT COUNT(*) FROM batch_cdc_event").fetchone()
    assert logged == (5,)
    con.close()


def test_an_equal_seq_from_a_new_event_is_stale(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "equal.duckdb")
    _load(con, data_dir, "claim_cdc_1.csv")
    apply_cdc(con, "B1")
    before = _state(con)
    con.execute("DELETE FROM stg_claim_cdc")
    con.execute("INSERT INTO stg_claim_cdc VALUES ('E90', 'CLM010', 'u', '3', 'paid', '1', '2024-03-09')")
    assert apply_cdc(con, "B2") == {"applied": 0, "duplicates": 0, "stale": 1, "deleted": 0}
    assert _state(con) == before
    con.close()
