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


def test_closed_keys_boundaries_and_surrogate_keys(tmp_path: Path) -> None:
    con = connect(tmp_path / "edges.duckdb")
    con.execute(
        "CREATE TABLE dim_t (t_sk BIGINT, k VARCHAR, v VARCHAR, effective_from TIMESTAMP, "
        "effective_to TIMESTAMP, is_current BOOLEAN)"
    )
    con.execute(
        """
        INSERT INTO dim_t VALUES
        (1, 'K1', 'a', TIMESTAMP '2024-01-01', TIMESTAMP '2024-02-01', FALSE),
        (2, 'K1', 'b', TIMESTAMP '2024-02-01', TIMESTAMP '2024-06-01', FALSE),
        (3, 'K2', 'x', TIMESTAMP '2024-03-01', NULL, TRUE),
        (7, 'K3', 'p', TIMESTAMP '2024-01-01', NULL, TRUE)
        """
    )
    # No op column here, while another table in the database does have one.
    con.execute("CREATE TABLE chg (k VARCHAR, v VARCHAR, updated_at TIMESTAMP)")
    con.execute(
        """
        INSERT INTO chg VALUES
        ('K1', 'c', TIMESTAMP '2024-03-01'),
        ('K1', 'd', TIMESTAMP '2024-06-01'),
        ('K9', 'n', TIMESTAMP '2024-05-01')
        """
    )
    con.execute("CREATE TABLE chg_ops (k VARCHAR, v VARCHAR, updated_at TIMESTAMP, op VARCHAR)")
    con.execute(
        """
        INSERT INTO chg_ops VALUES
        ('K2', 'x', TIMESTAMP '2024-03-01', 'delete'),
        ('K3', 'p', TIMESTAMP '2024-04-01', 'delete'),
        ('K404', 'z', TIMESTAMP '2024-04-01', 'delete')
        """
    )

    def merge(changes: str) -> dict[str, int]:
        return merge_scd2(con, dest="dim_t", key="k", attrs=["v"], sk="t_sk", changes=changes)

    # K1 is closed until 2024-06-01: a change inside that history is stale, one at its end reopens the key.
    assert merge("chg") == {"inserted": 2, "closed": 0, "unchanged": 0, "stale": 1}
    new_rows = con.execute("SELECT k, v, t_sk FROM dim_t WHERE t_sk > 7 ORDER BY t_sk").fetchall()
    assert new_rows == [("K9", "n", 8), ("K1", "d", 9)]
    assert con.execute("SELECT COUNT(*), COUNT(DISTINCT t_sk) FROM dim_t").fetchone() == (6, 6)

    # A delete at exactly effective_from is stale, a later one closes, an unknown key is unchanged.
    assert merge("chg_ops") == {"inserted": 0, "closed": 1, "unchanged": 1, "stale": 1}
    state = con.execute("SELECT k, is_current FROM dim_t WHERE k IN ('K2', 'K3') ORDER BY k").fetchall()
    assert state == [("K2", True), ("K3", False)]
    assert scd2_overlap_count(con, "dim_t", "k") == 0
    con.close()
