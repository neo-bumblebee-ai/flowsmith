from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_scd2, scd2_overlap_count
from warehouse.scd2_backdated import apply_backdated, rekey_facts
from warehouse.sqlutil import connect


def _prepared(tmp_path: Path, data_dir: Path):
    con = connect(tmp_path / "backdated.duckdb")
    for table, name in (
        ("stg_policyholders", "policyholders"),
        ("stg_policyholder_backdated", "policyholder_backdated"),
    ):
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{data_dir / (name + '.csv')}')")
    build_scd2(
        con,
        source="stg_policyholders",
        key="policyholder_id",
        attrs=["name", "country_code"],
        dest="dim_policyholder",
        sk="policyholder_sk",
    )
    return con


def _apply(con) -> dict[str, int]:
    return apply_backdated(
        con,
        dest="dim_policyholder",
        key="policyholder_id",
        attrs=["name", "country_code"],
        sk="policyholder_sk",
        changes="stg_policyholder_backdated",
    )


def _holders(con) -> list[tuple]:
    return con.execute(
        "SELECT policyholder_sk, policyholder_id, country_code, CAST(CAST(effective_from AS DATE) AS VARCHAR), "
        "CAST(CAST(effective_to AS DATE) AS VARCHAR), is_current "
        "FROM dim_policyholder ORDER BY policyholder_id, effective_from"
    ).fetchall()


def test_sample_feed_splits_corrects_and_merges(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    assert _apply(con) == {"inserted": 4, "corrected": 1, "merged": 2, "unchanged": 1, "superseded": 1}
    assert _holders(con) == [
        (1, "PH001", "US", "2024-01-01", "2024-03-01", False),
        (6, "PH001", "CA", "2024-03-01", "2024-05-01", False),
        (2, "PH001", "GB", "2024-05-01", None, True),
        (3, "PH002", "CH", "2024-01-01", None, True),
        (4, "PH003", "FR", "2023-11-01", None, True),
        (5, "PH004", "SG", "2024-09-01", None, True),
        (7, "PH006", "MX", "2024-04-01", None, True),
    ]
    con.close()


def test_running_the_feed_again_changes_nothing(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    _apply(con)
    before = _holders(con)
    assert _apply(con) == {"inserted": 0, "corrected": 0, "merged": 0, "unchanged": 6, "superseded": 1}
    assert _holders(con) == before
    con.close()


def test_history_stays_consistent(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    _apply(con)
    assert scd2_overlap_count(con, "dim_policyholder", "policyholder_id") == 0
    wrong_flag = con.execute(
        "SELECT COUNT(*) FROM dim_policyholder WHERE is_current <> (effective_to IS NULL)"
    ).fetchone()
    assert wrong_flag == (0,)
    current = con.execute(
        "SELECT policyholder_id, COUNT(*) FILTER (WHERE is_current) FROM dim_policyholder GROUP BY 1 ORDER BY 1"
    ).fetchall()
    assert current == [("PH001", 1), ("PH002", 1), ("PH003", 1), ("PH004", 1), ("PH006", 1)]
    assert con.execute("SELECT COUNT(*), COUNT(DISTINCT policyholder_sk) FROM dim_policyholder").fetchone() == (7, 7)
    con.close()


def _edges(tmp_path: Path):
    con = connect(tmp_path / "edges.duckdb")
    con.execute(
        "CREATE TABLE dim_t (t_sk BIGINT, k VARCHAR, v VARCHAR, effective_from TIMESTAMP, "
        "effective_to TIMESTAMP, is_current BOOLEAN)"
    )
    con.execute(
        """
        INSERT INTO dim_t VALUES
        (1, 'K1', 'a', TIMESTAMP '2024-01-01', TIMESTAMP '2024-03-01', FALSE),
        (2, 'K1', 'b', TIMESTAMP '2024-03-01', TIMESTAMP '2024-06-01', FALSE),
        (3, 'K2', 'x', TIMESTAMP '2024-02-01', TIMESTAMP '2024-04-01', FALSE),
        (4, 'K2', 'y', TIMESTAMP '2024-06-01', NULL, TRUE),
        (5, 'K3', 'p', TIMESTAMP '2024-01-01', TIMESTAMP '2024-03-01', FALSE),
        (6, 'K3', 'q', TIMESTAMP '2024-03-01', TIMESTAMP '2024-06-01', FALSE),
        (9, 'K3', 'p', TIMESTAMP '2024-06-01', NULL, TRUE)
        """
    )
    con.execute("CREATE TABLE chg (k VARCHAR, v VARCHAR, changed_at VARCHAR)")
    con.execute(
        """
        INSERT INTO chg VALUES
        ('K1', 'zz', '2024-08-01'),
        ('K2', 'z', '2024-05-01'),
        ('K1', 'c', '2024-08-01'),
        ('K2', 'y', '2024-07-01'),
        ('K3', 'p', '2024-03-01'),
        ('K2', 'x', '2024-04-01')
        """
    )
    return con


def _versions(con) -> list[tuple]:
    return con.execute(
        "SELECT t_sk, k, v, CAST(CAST(effective_from AS DATE) AS VARCHAR), "
        "CAST(CAST(effective_to AS DATE) AS VARCHAR), is_current FROM dim_t ORDER BY k, effective_from"
    ).fetchall()


def test_gaps_closed_keys_chained_merges_and_key_reuse(tmp_path: Path) -> None:
    con = _edges(tmp_path)
    counts = apply_backdated(con, dest="dim_t", key="k", attrs=["v"], sk="t_sk", changes="chg", when="changed_at")
    assert counts == {"inserted": 3, "corrected": 1, "merged": 3, "unchanged": 1, "superseded": 1}
    assert _versions(con) == [
        (1, "K1", "a", "2024-01-01", "2024-03-01", False),
        (2, "K1", "b", "2024-03-01", "2024-06-01", False),
        # K1 was closed on 2024-06-01; the August change reopens it and leaves the gap alone.
        (7, "K1", "c", "2024-08-01", None, True),
        # The April change filled the gap with the same value as the version before it, so they merged.
        (3, "K2", "x", "2024-02-01", "2024-05-01", False),
        (6, "K2", "z", "2024-05-01", "2024-06-01", False),
        (4, "K2", "y", "2024-06-01", None, True),
        # Correcting the middle version made all three alike; the smallest key survives.
        (5, "K3", "p", "2024-01-01", None, True),
    ]
    assert scd2_overlap_count(con, "dim_t", "k") == 0
    con.close()


def test_facts_follow_the_version_in_effect_on_their_date(tmp_path: Path) -> None:
    con = _edges(tmp_path)
    apply_backdated(con, dest="dim_t", key="k", attrs=["v"], sk="t_sk", changes="chg", when="changed_at")
    con.execute("CREATE TABLE fact_t (fact_id VARCHAR, k VARCHAR, happened_on DATE, t_sk BIGINT)")
    con.execute(
        """
        INSERT INTO fact_t VALUES
        ('F1', 'K3', DATE '2024-04-15', 6),
        ('F2', 'K3', DATE '2024-07-01', 9),
        ('F3', 'K2', DATE '2024-05-01', 3),
        ('F4', 'K2', DATE '2024-04-30', 3),
        ('F5', 'K1', DATE '2024-07-01', 2),
        ('F6', 'K9', DATE '2024-01-01', NULL),
        ('F7', 'K1', DATE '2024-08-01', NULL),
        ('F8', 'K1', DATE '2024-01-01', 1)
        """
    )

    def rekey() -> int:
        return rekey_facts(
            con,
            fact="fact_t",
            fact_key="k",
            fact_date="happened_on",
            fact_sk="t_sk",
            dim="dim_t",
            dim_key="k",
            dim_sk="t_sk",
        )

    assert rekey() == 5
    assert con.execute("SELECT fact_id, t_sk FROM fact_t ORDER BY fact_id").fetchall() == [
        ("F1", 5),
        ("F2", 5),
        ("F3", 6),
        ("F4", 3),
        ("F5", None),
        ("F6", None),
        ("F7", 7),
        ("F8", 1),
    ]
    assert rekey() == 0
    con.close()
