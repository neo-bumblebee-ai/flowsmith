from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_claims, load_premiums
from warehouse.sqlutil import connect
from warehouse.staging import stage_all


def _loaded(tmp_path: Path, data_dir: Path):
    con = connect(tmp_path / "facts.duckdb")
    stage_all(con, data_dir)
    build_dimensions(con)
    load_premiums(con, "batch-1")
    load_claims(con, "batch-1")
    return con


def test_premium_surrogate_lookup_uses_the_effective_version(tmp_path: Path, data_dir: Path) -> None:
    con = _loaded(tmp_path, data_dir)
    rows = con.execute(
        """
        SELECT premium_id, policyholder_country, broker_id
        FROM fact_premium
        ORDER BY premium_id
        """
    ).fetchall()
    by_id = {row[0]: row for row in rows}
    assert by_id["PRM001"][1:] == ("US", "BR001")
    assert by_id["PRM002"][1:] == ("GB", "BR002")
    assert "PRM008" not in by_id
    late = con.execute("SELECT status, reason FROM late_arriving WHERE record_key = 'PRM008'").fetchone()
    assert late is not None and late[0] == "open"
    claim_count = con.execute("SELECT COUNT(*) FROM fact_claim").fetchone()
    assert claim_count is not None and claim_count[0] == 7
    con.close()


def test_reloading_premiums_does_not_duplicate(tmp_path: Path, data_dir: Path) -> None:
    con = _loaded(tmp_path, data_dir)
    load_premiums(con, "batch-1")
    count = con.execute("SELECT COUNT(*) FROM fact_premium").fetchone()
    assert count is not None and count[0] == 4
    con.close()
