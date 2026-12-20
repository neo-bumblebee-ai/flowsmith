from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

from warehouse.earning import build_earned_premium, build_unearned
from warehouse.sqlutil import connect

HEADER = "txn_id,policy_id,txn_type,effective_date,term_start,term_end,amount,currency_code"


def _stage(con, path: Path, table: str = "stg_premium_txn") -> None:
    con.execute(
        f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM read_csv_auto('{path}', header=true, all_varchar=true)"
    )


def _layers(con) -> list[tuple]:
    return con.execute(
        "SELECT txn_id, policy_id, currency_code, amount, CAST(earn_from AS VARCHAR), CAST(earn_to AS VARCHAR), "
        "layer_days, earned_days, earned_amount, return_amount FROM fact_premium_layer ORDER BY txn_id"
    ).fetchall()


def _months(con) -> list[tuple]:
    return con.execute(
        "SELECT policy_id, CAST(month_end AS VARCHAR), currency_code, earned_amount "
        "FROM fact_earned_premium_month ORDER BY policy_id, month_end"
    ).fetchall()


def _rejects(con) -> list[tuple]:
    return con.execute("SELECT record_key, rule_id, source, status FROM error_reject ORDER BY record_key").fetchall()


def test_sample_layers_months_and_rejects(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "earn.duckdb")
    _stage(con, data_dir / "premium_txn.csv")
    assert build_earned_premium(con, "b1") == {"layers": 6, "rejected": 8, "months": 20}
    assert _layers(con) == [
        ("T001", "EP001", "USD", D("1000.00"), "2024-01-01", "2025-01-01", 366, 366, D("1000.00"), D("0.00")),
        ("T002", "EP001", "USD", D("200.00"), "2024-03-16", "2025-01-01", 291, 291, D("200.00"), D("0.00")),
        ("T003", "EP002", "EUR", D("600.00"), "2024-02-15", "2024-05-10", 182, 85, D("280.22"), D("319.78")),
        ("T005", "EP002", "EUR", D("-90.00"), "2024-04-01", "2024-05-10", 136, 39, D("-25.81"), D("-64.19")),
        ("T013", "EP005", "USD", D("333.33"), "2024-11-10", "2025-02-10", 92, 92, D("333.33"), D("0.00")),
        ("T015", "EP006", "EUR", D("75.00"), "2024-05-01", "2024-05-01", 31, 0, D("0.00"), D("75.00")),
    ]
    assert _months(con) == [
        ("EP001", "2024-01-31", "USD", D("84.70")),
        ("EP001", "2024-02-29", "USD", D("79.23")),
        ("EP001", "2024-03-31", "USD", D("95.70")),
        ("EP001", "2024-04-30", "USD", D("102.59")),
        ("EP001", "2024-05-31", "USD", D("106.00")),
        ("EP001", "2024-06-30", "USD", D("102.59")),
        ("EP001", "2024-07-31", "USD", D("106.01")),
        ("EP001", "2024-08-31", "USD", D("106.00")),
        ("EP001", "2024-09-30", "USD", D("102.58")),
        ("EP001", "2024-10-31", "USD", D("106.01")),
        ("EP001", "2024-11-30", "USD", D("102.58")),
        ("EP001", "2024-12-31", "USD", D("106.01")),
        ("EP002", "2024-02-29", "EUR", D("49.45")),
        ("EP002", "2024-03-31", "EUR", D("102.20")),
        ("EP002", "2024-04-30", "EUR", D("79.05")),
        ("EP002", "2024-05-31", "EUR", D("23.71")),
        # Rounding each month on its own would give 112.32 for December and overshoot the total.
        ("EP005", "2024-11-30", "USD", D("76.09")),
        ("EP005", "2024-12-31", "USD", D("112.31")),
        ("EP005", "2025-01-31", "USD", D("112.32")),
        ("EP005", "2025-02-28", "USD", D("32.61")),
    ]
    assert _rejects(con) == [
        ("T006", "earning_after_cancel", "premium_txn", "open"),
        ("T007", "earning_term_invalid", "premium_txn", "open"),
        ("T008", "earning_no_policy", "premium_txn", "open"),
        ("T009", "earning_duplicate_new", "premium_txn", "open"),
        ("T010", "earning_outside_term", "premium_txn", "open"),
        ("T011", "earning_currency_mismatch", "premium_txn", "open"),
        ("T012", "earning_after_cancel", "premium_txn", "open"),
        ("T014", "earning_bad_type", "premium_txn", "open"),
    ]
    con.close()


def test_months_add_up_to_what_each_policy_earned(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "sum.duckdb")
    _stage(con, data_dir / "premium_txn.csv")
    build_earned_premium(con, "b1")
    by_layer = dict(
        con.execute("SELECT policy_id, SUM(earned_amount) FROM fact_premium_layer GROUP BY policy_id").fetchall()
    )
    by_month = dict(
        con.execute("SELECT policy_id, SUM(earned_amount) FROM fact_earned_premium_month GROUP BY policy_id").fetchall()
    )
    assert by_layer == {"EP001": D("1200.00"), "EP002": D("254.41"), "EP005": D("333.33"), "EP006": D("0.00")}
    assert by_month == {"EP001": D("1200.00"), "EP002": D("254.41"), "EP005": D("333.33")}
    con.close()


def test_unearned_counts_the_valuation_day_as_earned(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "unearned.duckdb")
    _stage(con, data_dir / "premium_txn.csv")
    build_earned_premium(con, "b1")

    def unearned(as_of: str) -> list[tuple]:
        assert build_unearned(con, as_of) == 4
        return con.execute(
            "SELECT policy_id, currency_code, CAST(as_of AS VARCHAR), written_amount, earned_to_date, unearned_amount "
            "FROM mart_unearned_premium ORDER BY policy_id"
        ).fetchall()

    assert unearned("2024-06-30") == [
        ("EP001", "USD", "2024-06-30", D("1200.00"), D("570.81"), D("629.19")),
        ("EP002", "EUR", "2024-06-30", D("254.41"), D("254.41"), D("0.00")),
        ("EP005", "USD", "2024-06-30", D("333.33"), D("0.00"), D("333.33")),
        ("EP006", "EUR", "2024-06-30", D("0.00"), D("0.00"), D("0.00")),
    ]
    first_day = unearned("2024-01-01")
    assert first_day[0] == ("EP001", "USD", "2024-01-01", D("1200.00"), D("2.73"), D("1197.27"))
    before = unearned("2023-12-31")
    assert [row[4] for row in before] == [D("0.00")] * 4
    after = unearned("2025-06-01")
    assert [row[5] for row in after] == [D("0.00")] * 4
    # The day before a cancellation is the last earned day of a cancelled policy.
    assert unearned("2024-05-09")[1][3:] == (D("254.41"), D("254.41"), D("0.00"))
    assert unearned("2024-05-08")[1][3:] == (D("254.41"), D("251.77"), D("2.64"))
    con.close()


def test_running_again_replaces_everything(tmp_path: Path, data_dir: Path) -> None:
    con = connect(tmp_path / "again.duckdb")
    _stage(con, data_dir / "premium_txn.csv")
    first = build_earned_premium(con, "b1")
    layers, months = _layers(con), _months(con)
    assert build_earned_premium(con, "b2") == first
    assert (_layers(con), _months(con)) == (layers, months)
    assert len(_rejects(con)) == 8
    batches = con.execute(
        "SELECT DISTINCT batch_id FROM fact_premium_layer UNION SELECT DISTINCT batch_id FROM fact_earned_premium_month"
    ).fetchall()
    assert batches == [("b2",)]
    con.close()


def test_cancellation_ties_boundaries_and_rounding(tmp_path: Path) -> None:
    feed = tmp_path / "edges.csv"
    feed.write_text(
        "\n".join(
            [
                HEADER,
                "A1,P1,new,2023-01-01,2023-01-01,2024-01-01,365.00,USD",
                "A2,P1,cancel,2023-03-01,,,,USD",
                "A3,P1,cancel,2023-02-01,,,,USD",
                "A4,P1,cancel,2023-02-01,,,,USD",
                "A5,P1,endorsement,2023-01-31,,,33.40,USD",
                "A6,P1,endorsement,2023-02-01,,,5.00,USD",
                "B1,P2,new,2023-05-01,2023-05-01,2023-04-01,10.00,USD",
                "B2,P2,new,2023-05-01,2023-05-01,2023-05-11,10.00,USD",
                "B3,P2,cancel,2023-05-11,,,,USD",
                "B4,P2,cancel,2023-04-30,,,,USD",
                "B5,P2,endorsement,2023-05-10,,,0.05,USD",
                "C1,P3,new,2023-06-01,2023-06-01,2023-06-03,0.05,USD",
                "C2,P3,cancel,2023-06-02,,,,USD",
                "C3,P3,endorsement,2023-06-01,,,-0.05,USD",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    con = connect(tmp_path / "edges.duckdb")
    _stage(con, feed, "stg_other_feed")
    counts = build_earned_premium(con, "b1", source_table="stg_other_feed")
    assert counts == {"layers": 6, "rejected": 6, "months": 3}
    assert _layers(con) == [
        ("A1", "P1", "USD", D("365.00"), "2023-01-01", "2023-02-01", 365, 31, D("31.00"), D("334.00")),
        ("A5", "P1", "USD", D("33.40"), "2023-01-31", "2023-02-01", 335, 1, D("0.10"), D("33.30")),
        ("B2", "P2", "USD", D("10.00"), "2023-05-01", "2023-05-11", 10, 10, D("10.00"), D("0.00")),
        ("B5", "P2", "USD", D("0.05"), "2023-05-10", "2023-05-11", 1, 1, D("0.05"), D("0.00")),
        # Half a cent rounds away from zero, for negative amounts too.
        ("C1", "P3", "USD", D("0.05"), "2023-06-01", "2023-06-02", 2, 1, D("0.03"), D("0.02")),
        ("C3", "P3", "USD", D("-0.05"), "2023-06-01", "2023-06-02", 2, 1, D("-0.03"), D("-0.02")),
    ]
    assert _months(con) == [
        ("P1", "2023-01-31", "USD", D("31.10")),
        ("P2", "2023-05-31", "USD", D("10.05")),
        ("P3", "2023-06-30", "USD", D("0.00")),
    ]
    assert [(key, rule) for key, rule, _, _ in _rejects(con)] == [
        ("A2", "earning_after_cancel"),
        ("A4", "earning_after_cancel"),
        ("A6", "earning_after_cancel"),
        ("B1", "earning_term_invalid"),
        ("B3", "earning_outside_term"),
        ("B4", "earning_outside_term"),
    ]
    con.close()
