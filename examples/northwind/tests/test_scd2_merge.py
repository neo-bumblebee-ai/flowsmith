from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_scd2, scd2_overlap_count
from warehouse.scd2_merge import merge_scd2
from warehouse.sqlutil import connect


def _prepared(tmp_path: Path, data_dir: Path):
    con = connect(tmp_path / "merge.duckdb")
    holders = data_dir / "policyholders.csv"
    con.execute(f"CREATE TABLE stg_policyholders AS SELECT * FROM read_csv_auto('{holders}')")
    changes = data_dir / "policyholder_changes.csv"
    con.execute(f"CREATE TABLE stg_policyholder_changes AS SELECT * FROM read_csv_auto('{changes}')")
    build_scd2(
        con,
        source="stg_policyholders",
        key="policyholder_id",
        attrs=["name", "country_code"],
        dest="dim_policyholder",
        sk="policyholder_sk",
    )
    return con


def _merge(con):
    return merge_scd2(
        con,
        dest="dim_policyholder",
        key="policyholder_id",
        attrs=["name", "country_code"],
        sk="policyholder_sk",
        changes="stg_policyholder_changes",
    )


def test_merge_counts_and_versions(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    counts = _merge(con)
    assert counts == {"inserted": 3, "closed": 3, "unchanged": 1, "stale": 1}
    ada = con.execute(
        "SELECT country_code, CAST(effective_from AS DATE), CAST(effective_to AS DATE), is_current "
        "FROM dim_policyholder WHERE policyholder_id = 'PH001' ORDER BY effective_from"
    ).fetchall()
    assert [row[0] for row in ada] == ["US", "GB", "FR"]
    assert str(ada[1][2]) == "2024-09-01" and str(ada[2][2]) == "None"
    assert [row[3] for row in ada] == [False, False, True]
    con.close()


def test_delete_closes_without_a_new_row_and_new_keys_insert(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    _merge(con)
    chiara = con.execute(
        "SELECT CAST(effective_to AS DATE), is_current FROM dim_policyholder WHERE policyholder_id = 'PH003'"
    ).fetchall()
    assert len(chiara) == 1 and str(chiara[0][0]) == "2024-08-01" and chiara[0][1] is False
    omar = con.execute(
        "SELECT country_code, is_current FROM dim_policyholder WHERE policyholder_id = 'PH005'"
    ).fetchall()
    assert omar == [("AE", True)]
    con.close()


def test_running_the_feed_twice_changes_nothing(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    _merge(con)
    before = con.execute("SELECT * FROM dim_policyholder ORDER BY policyholder_sk").fetchall()
    again = _merge(con)
    assert again["inserted"] == 0 and again["closed"] == 0
    assert con.execute("SELECT * FROM dim_policyholder ORDER BY policyholder_sk").fetchall() == before
    con.close()


def test_merged_dimension_has_no_overlaps_and_one_current_row_per_key(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    _merge(con)
    assert scd2_overlap_count(con, "dim_policyholder", "policyholder_id") == 0
    too_many = con.execute(
        "SELECT COUNT(*) FROM (SELECT policyholder_id FROM dim_policyholder WHERE is_current "
        "GROUP BY policyholder_id HAVING COUNT(*) > 1)"
    ).fetchone()
    assert too_many == (0,)
    con.close()
