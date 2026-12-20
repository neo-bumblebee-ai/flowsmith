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


def test_snapshots_add_up_across_rows_and_months(tmp_path: Path, extended_data) -> None:
    data = extended_data(
        {
            # A second February premium, a second May payment, a claim that is paid but never
            # reserved, and an exposure row that sits exactly on its limit.
            "premiums.csv": ["PRM020,POL001,2024-02-20,400,100,USD"],
            "claims.csv": [
                "CTX020,CLM001,POL001,paid,300,2024-05-20",
                "CTX021,CLM003,POL001,reported,0,2024-07-01",
                "CTX022,CLM003,POL001,paid,200,2024-08-05",
            ],
            "exposure_month.csv": ["2024-10-31,PH001,BY001,POL001,150000,150000,USD,false"],
        }
    )
    con = connect(tmp_path / "snap.duckdb")
    stage_all(con, data)
    build_dimensions(con)
    load_premiums(con, "batch-1")
    load_claims(con, "batch-1")
    stats = build_snapshots(con, "batch-1")
    assert stats == {"decisions": 4, "exposure_loaded": 4, "exposure_rejected": 1}

    on_limit = con.execute(
        "SELECT over_limit_flag, CAST(utilization_pct AS DOUBLE) FROM fact_credit_exposure_month "
        "WHERE buyer_id = 'BY001' AND month_end = DATE '2024-10-31'"
    ).fetchone()
    assert on_limit == (False, 1.0)

    months = con.execute(
        "SELECT policy_id, CAST(month_end AS VARCHAR), CAST(written_amount AS DOUBLE), "
        "CAST(earned_amount AS DOUBLE), CAST(paid_amount AS DOUBLE) "
        "FROM fact_policy_exposure_month ORDER BY month_end, policy_id"
    ).fetchall()
    assert months == [
        ("POL001", "2024-02-29", 10400.0, 2600.0, 0.0),
        ("POL002", "2024-03-31", 8000.0, 2000.0, 0.0),
        ("POL003", "2024-04-30", 5000.0, 1250.0, 0.0),
        ("POL001", "2024-05-31", 0.0, 0.0, 1800.0),
        ("POL001", "2024-07-31", 12000.0, 6000.0, 0.0),
        ("POL001", "2024-08-31", 0.0, 0.0, 200.0),
    ]

    claims = con.execute(
        "SELECT claim_id, policy_id, status, CAST(CAST(reported_at AS DATE) AS VARCHAR), "
        "CAST(CAST(first_paid_at AS DATE) AS VARCHAR), CAST(latest_reserve AS DOUBLE), CAST(total_paid AS DOUBLE) "
        "FROM fact_claim_lifecycle ORDER BY claim_id"
    ).fetchall()
    assert claims == [
        ("CLM001", "POL001", "closed", "2024-03-01", "2024-05-01", 2500.0, 1800.0),
        ("CLM002", "POL002", "open", "2024-04-10", None, 1000.0, 0.0),
        ("CLM003", "POL001", "open", "2024-07-01", "2024-08-05", 0.0, 200.0),
    ]

    ratios = con.execute(
        "SELECT policy_id, CAST(earned_amount AS DOUBLE), CAST(incurred_amount AS DOUBLE), "
        "round(CAST(loss_ratio AS DOUBLE), 4) FROM mart_loss_ratio ORDER BY policy_id"
    ).fetchall()
    assert ratios == [
        ("POL001", 8600.0, 4500.0, round(4500 / 8600, 4)),
        ("POL002", 2000.0, 1000.0, 0.5),
        ("POL003", 1250.0, 0.0, 0.0),
    ]

    # Running the snapshots again for the same batch leaves every table as it was.
    assert build_snapshots(con, "batch-1") == stats
    counts = [
        con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("fact_credit_decision", "fact_credit_exposure_month", "fact_policy_exposure_month")
    ]
    assert counts == [4, 4, 6]
    con.close()
