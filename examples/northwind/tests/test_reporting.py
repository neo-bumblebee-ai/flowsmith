from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path

from warehouse.daily import run_daily
from warehouse.reporting import MARTS, build_reports, export_report, main
from warehouse.sqlutil import connect

INBOX = (
    "policyholder_changes.csv",
    "claim_cdc_1.csv",
    "claim_cdc_2.csv",
    "premiums_drift_added.csv",
    "premiums_drift_types.csv",
)


def _loaded(tmp_path: Path, data_dir: Path, rules_path: Path) -> Path:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name in INBOX:
        shutil.copy(data_dir / name, inbox / name)
    db = tmp_path / "warehouse.duckdb"
    run_daily(db, data_dir, "2024-12-31", rules_path=rules_path, outbox=tmp_path / "outbox", inbox=inbox, notifiers=[])
    return db


def test_marts_match_the_sample_warehouse(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    con = connect(_loaded(tmp_path, data_dir, rules_path))
    try:
        counts = build_reports(con)
        assert counts == {
            "mart_premium_month": 4,
            "mart_claim_status": 2,
            "mart_credit_watchlist": 2,
            "mart_load_health": 2,
        }
        premium = con.execute(
            "SELECT month_end::VARCHAR, product_code, line_of_business, currency_code, written_amount, earned_amount "
            "FROM mart_premium_month ORDER BY month_end"
        ).fetchall()
        assert premium[0] == ("2024-02-29", "TC", "trade_credit", "USD", Decimal("10000.00"), Decimal("2500.00"))
        assert premium[2] == ("2024-04-30", "PR", "property", "EUR", Decimal("5000.00"), Decimal("1250.00"))
        claims = con.execute(
            "SELECT claim_id, currency_code, status, days_to_first_payment FROM mart_claim_status ORDER BY claim_id"
        ).fetchall()
        assert claims == [("CLM001", "USD", "closed", 61), ("CLM002", "EUR", "open", None)]
        watch = con.execute(
            "SELECT buyer_id, month_end::VARCHAR, over_limit_flag FROM mart_credit_watchlist "
            "ORDER BY utilization_pct DESC"
        ).fetchall()
        assert watch == [("BY002", "2024-09-30", True), ("BY001", "2024-08-31", False)]
    finally:
        con.close()


def test_load_health_counts_each_batch(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    con = connect(_loaded(tmp_path, data_dir, rules_path))
    try:
        build_reports(con)
        health = {row["batch_id"]: row for row in export_report(con)["mart_load_health"]}
        core = health["2024-12-31"]
        assert core["steps_failed"] == 0 and core["steps_succeeded"] > 0
        assert core["dq_block_failures"] == 0 and core["dq_warn_failures"] == 1
        assert (core["open_rejects"], core["open_late"]) == (1, 1)
        assert (core["drift_warned"], core["drift_blocked"]) == (1, 1)
        premiums = health["2024-12-31-premiums-1"]
        assert (premiums["open_rejects"], premiums["drift_blocked"]) == (0, 0)
    finally:
        con.close()


def test_refresh_is_repeatable_and_never_mixes_currencies(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    con = connect(_loaded(tmp_path, data_dir, rules_path))
    try:
        first = build_reports(con)
        before = export_report(con)
        assert build_reports(con) == first
        assert export_report(con) == before
        assert set(before) == {*MARTS, "totals_by_currency"}
        totals = {row["currency_code"]: row for row in before["totals_by_currency"]}
        assert totals["USD"]["written_amount"] == Decimal("22000.00")
        assert totals["EUR"]["written_amount"] == Decimal("13000.00")
        assert totals["USD"]["total_paid"] == Decimal("1500.00")
        assert totals["EUR"]["open_reserve"] == Decimal("1000.00")

        # A second premium in the same month and product, but another currency, stays on its own row.
        con.execute(
            "INSERT INTO fact_premium SELECT 'PRM900', policy_id, policy_sk, policyholder_sk, policyholder_country, "
            "product_code, broker_id, 'EUR', posted_at, date_key, 700, 100, batch_id "
            "FROM fact_premium WHERE premium_id = 'PRM001'"
        )
        build_reports(con)
        february = con.execute(
            "SELECT currency_code, written_amount FROM mart_premium_month "
            "WHERE month_end = DATE '2024-02-29' ORDER BY currency_code"
        ).fetchall()
        assert february == [("EUR", Decimal("700.00")), ("USD", Decimal("10000.00"))]
    finally:
        con.close()


def test_marts_add_up_and_keep_rows_without_a_match(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    con = connect(_loaded(tmp_path, data_dir, rules_path))
    try:
        # A second USD premium in February, a premium on a product the dimension does not know,
        # and a second USD claim on a policy with no current dimension row.
        con.execute(
            "INSERT INTO fact_premium SELECT 'PRM901', policy_id, policy_sk, policyholder_sk, policyholder_country, "
            "product_code, broker_id, currency_code, posted_at, date_key, 300, 50, batch_id "
            "FROM fact_premium WHERE premium_id = 'PRM001'"
        )
        con.execute(
            "INSERT INTO fact_premium SELECT 'PRM902', policy_id, policy_sk, policyholder_sk, policyholder_country, "
            "'ZZ', broker_id, currency_code, posted_at, date_key, 40, 10, batch_id "
            "FROM fact_premium WHERE premium_id = 'PRM001'"
        )
        con.execute(
            "INSERT INTO fact_claim_lifecycle SELECT 'CLM900', policy_id, reported_at, first_paid_at, 800, 200, "
            "'open', batch_id FROM fact_claim_lifecycle WHERE claim_id = 'CLM001'"
        )
        con.execute(
            "INSERT INTO fact_claim_lifecycle SELECT 'CLM901', 'POL999', reported_at, NULL, 10, 0, 'open', batch_id "
            "FROM fact_claim_lifecycle WHERE claim_id = 'CLM001'"
        )
        con.execute(
            "INSERT INTO fact_claim_lifecycle SELECT 'CLM902', policy_id, reported_at, NULL, 150, 0, 'open', batch_id "
            "FROM fact_claim_lifecycle WHERE claim_id = 'CLM001'"
        )
        con.execute(
            "INSERT INTO fact_premium SELECT 'PRM903', policy_id, policy_sk, policyholder_sk, policyholder_country, "
            "product_code, broker_id, 'GBP', posted_at, date_key, 60, 20, batch_id "
            "FROM fact_premium WHERE premium_id = 'PRM001'"
        )
        counts = build_reports(con)
        assert counts["mart_premium_month"] == 6
        assert counts["mart_claim_status"] == 5
        february = con.execute(
            "SELECT product_code, line_of_business, written_amount, earned_amount, premium_count "
            "FROM mart_premium_month WHERE month_end = DATE '2024-02-29' ORDER BY product_code, written_amount"
        ).fetchall()
        assert february == [
            ("TC", "trade_credit", Decimal("60.00"), Decimal("20.00"), 1),
            ("TC", "trade_credit", Decimal("10300.00"), Decimal("2550.00"), 2),
            ("ZZ", None, Decimal("40.00"), Decimal("10.00"), 1),
        ]
        orphan = con.execute(
            "SELECT product_code, currency_code FROM mart_claim_status WHERE claim_id = 'CLM901'"
        ).fetchone()
        assert orphan == (None, None)
        totals = {row["currency_code"]: row for row in export_report(con)["totals_by_currency"]}
        assert totals["USD"]["written_amount"] == Decimal("22340.00")
        assert totals["USD"]["earned_amount"] == Decimal("8560.00")
        assert totals["USD"]["total_paid"] == Decimal("1700.00")
        assert totals["USD"]["open_reserve"] == Decimal("950.00")
        assert (totals["GBP"]["total_paid"], totals["GBP"]["open_reserve"]) == (Decimal("0"), Decimal("0"))
        assert totals["EUR"]["total_paid"] == Decimal("0.00")
    finally:
        con.close()


def test_command_line_writes_the_export(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    db = _loaded(tmp_path, data_dir, rules_path)
    out = tmp_path / "out" / "nested" / "report.json"
    assert main(["--db", str(db), "--out", str(out)]) == 0
    assert main(["--db", str(db), "--out", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert [row["currency_code"] for row in written["totals_by_currency"]] == ["EUR", "USD"]
    assert written["totals_by_currency"][1]["written_amount"] == "22000.00"
    assert len(written["mart_load_health"]) == 2


def test_reports_build_before_any_inbox_file_arrives(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    db = tmp_path / "warehouse.duckdb"
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    run_daily(db, data_dir, "day-1", rules_path=rules_path, outbox=tmp_path / "outbox", inbox=inbox, notifiers=[])
    con = connect(db)
    try:
        counts = build_reports(con)
        assert counts["mart_load_health"] == 1
        row = export_report(con)["mart_load_health"][0]
        assert (row["drift_warned"], row["drift_blocked"]) == (0, 0)
    finally:
        con.close()
