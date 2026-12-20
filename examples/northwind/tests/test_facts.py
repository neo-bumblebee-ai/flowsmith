from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_claims, load_premiums
from warehouse.quarantine import Reject, mark_resolved, open_rejects, quarantine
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


def test_zero_is_loaded_negative_is_quarantined_and_strict_mode_rejects(tmp_path: Path, extended_data) -> None:
    data = extended_data(
        {
            "premiums.csv": [
                "PRM031,POL002,2024-06-01,0,0,EUR",
                "PRM032,POL002,2024-06-02,-5,0,EUR",
                "PRM033,POL002,2024-06-03,5,-1,EUR",
            ]
        }
    )
    con = connect(tmp_path / "amounts.duckdb")
    stage_all(con, data)
    build_dimensions(con)
    stats = load_premiums(con, "batch-1")
    assert (stats["loaded"], stats["rejected"], stats["late"]) == (5, 2, 1)
    assert stats["max_posted_at"].startswith("2024-07-15")
    loaded = con.execute("SELECT COUNT(*) FROM fact_premium WHERE premium_id = 'PRM031'").fetchone()
    assert loaded == (1,)
    rejects = sorted((r.record_key, r.rule_id, r.batch_id) for r in open_rejects(con, source="premiums"))
    assert rejects == [
        ("PRM032", "premium_amount_non_negative", "batch-1"),
        ("PRM033", "premium_amount_non_negative", "batch-1"),
    ]
    # With strict_fk the unknown policy is a reject, not a late arrival.
    strict = load_premiums(con, "batch-2", strict_fk=True)
    assert (strict["rejected"], strict["late"]) == (3, 0)
    con.close()


def test_rejects_are_replaced_filtered_and_resolved_by_key(tmp_path: Path) -> None:
    con = connect(tmp_path / "rejects.duckdb")

    def reject(key: str, source: str, batch: str, payload: dict | None = None) -> None:
        quarantine(
            con, Reject(record_key=key, rule_id="r1", reason="bad", source=source, batch_id=batch, payload=payload)
        )

    reject("K1", "premiums", "b1")
    reject("K1", "claims", "b1")
    reject("K2", "premiums", "b1", {"amount": "5"})
    reject("K1", "premiums", "b2")

    def keys(**filters: str) -> list[tuple[str, str, str]]:
        return sorted((r.record_key, r.source, r.batch_id) for r in open_rejects(con, **filters))

    assert keys() == [("K1", "claims", "b1"), ("K1", "premiums", "b2"), ("K2", "premiums", "b1")]
    assert keys(batch_id="b1") == [("K1", "claims", "b1"), ("K2", "premiums", "b1")]
    assert keys(source="premiums") == [("K1", "premiums", "b2"), ("K2", "premiums", "b1")]
    assert keys(batch_id="b1", source="premiums") == [("K2", "premiums", "b1")]
    assert [r.payload for r in open_rejects(con, batch_id="b1", source="premiums")] == [{"amount": "5"}]

    mark_resolved(con, "K2", "b9")
    assert keys() == [("K1", "claims", "b1"), ("K1", "premiums", "b2")]
    mark_resolved(con, "K1", "b10")
    assert keys() == []
    resolved = con.execute(
        "SELECT record_key, source, status, resolution_batch_id FROM error_reject ORDER BY record_key, source"
    ).fetchall()
    assert resolved == [
        ("K1", "claims", "resolved", "b10"),
        ("K1", "premiums", "resolved", "b10"),
        ("K2", "premiums", "resolved", "b9"),
    ]
    con.close()
