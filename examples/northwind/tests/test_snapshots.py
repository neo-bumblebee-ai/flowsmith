from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions
from warehouse.facts import load_claims, load_premiums
from warehouse.snapshots import build_snapshots
from warehouse.sqlutil import connect
from warehouse.staging import stage_all


def test_credit_snapshots_and_claim_lifecycle(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "snap.duckdb")
    stage_all(con, data_dir)
    build_dimensions(con)
    load_premiums(con, "batch-1")
    load_claims(con, "batch-1")
    stats = build_snapshots(con, "batch-1")
    assert stats["decisions"] == 4
    assert stats["exposure_loaded"] == 3
    assert stats["exposure_rejected"] == 1

    decision = con.execute(
        """
        SELECT decision_type, CAST(approved_amount AS DOUBLE)
        FROM fact_credit_decision
        WHERE decision_id = 'CD002'
        """
    ).fetchone()
    assert decision == ("increase", 150000.0)

    rejected = con.execute(
        """
        SELECT rule_id FROM error_reject
        WHERE record_key = '2024-08-31|PH003|BY003' AND status = 'open'
        """
    ).fetchone()
    assert rejected == ("exposure_within_limit",)

    flagged = con.execute(
        """
        SELECT over_limit_flag, utilization_pct > 1
        FROM fact_credit_exposure_month
        WHERE buyer_id = 'BY002' AND month_end = DATE '2024-09-30'
        """
    ).fetchone()
    assert flagged == (True, True)

    lifecycle = con.execute(
        """
        SELECT status, CAST(total_paid AS DOUBLE), CAST(latest_reserve AS DOUBLE)
        FROM fact_claim_lifecycle
        WHERE claim_id = 'CLM001'
        """
    ).fetchone()
    assert lifecycle == ("closed", 1500.0, 2500.0)

    ratio = con.execute("SELECT loss_ratio < 1.5 FROM mart_loss_ratio WHERE policy_id = 'POL001'").fetchone()
    assert ratio == (True,)

    february = con.execute(
        """
        SELECT CAST(written_amount AS DOUBLE)
        FROM fact_policy_exposure_month
        WHERE policy_id = 'POL001' AND month_end = DATE '2024-02-29'
        """
    ).fetchone()
    assert february == (10000.0,)
    con.close()
