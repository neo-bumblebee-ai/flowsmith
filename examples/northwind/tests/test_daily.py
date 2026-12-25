from __future__ import annotations

import shutil
from pathlib import Path

from warehouse.daily import run_daily
from warehouse.dims import scd2_overlap_count
from warehouse.sqlutil import connect

INBOX = (
    "policyholder_changes.csv",
    "claim_cdc_1.csv",
    "claim_cdc_2.csv",
    "premiums_drift_added.csv",
    "premiums_drift_types.csv",
)


def _inbox(tmp_path: Path, data_dir: Path, names: tuple[str, ...]) -> Path:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    for name in names:
        shutil.copy(data_dir / name, inbox / name)
    return inbox


def _run(tmp_path: Path, data_dir: Path, rules_path: Path, batch_id: str) -> dict:
    return run_daily(
        tmp_path / "warehouse.duckdb",
        data_dir,
        batch_id,
        rules_path=rules_path,
        outbox=tmp_path / "outbox",
        inbox=tmp_path / "inbox",
        notifiers=[],
    )


def test_first_daily_load_runs_every_step(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    inbox = _inbox(tmp_path, data_dir, INBOX)
    report = _run(tmp_path, data_dir, rules_path, "day-1")

    assert report["core_premium_rows"] == 4
    merge = report["policyholder_changes"][0]
    assert (merge["inserted"], merge["closed"], merge["unchanged"], merge["stale"]) == (3, 3, 1, 1)
    first, second = report["claim_cdc"]
    assert (first["applied"], first["duplicates"], first["stale"], first["deleted"]) == (4, 1, 0, 1)
    assert (second["applied"], second["duplicates"], second["stale"], second["deleted"]) == (2, 1, 1, 0)
    decisions = {item["file"]: item["decision"] for item in report["premiums"]}
    assert decisions == {"premiums_drift_added.csv": "warn", "premiums_drift_types.csv": "block"}

    assert not list(inbox.glob("*.csv"))
    assert (inbox / "rejected" / "day-1" / "premiums_drift_types.csv").exists()
    assert (inbox / "processed" / "day-1" / "claim_cdc_2.csv").exists()

    con = connect(tmp_path / "warehouse.duckdb")
    assert scd2_overlap_count(con, "dim_policyholder", "policyholder_id") == 0
    # The premium batches that follow the merge must not rebuild the dimension and lose its history.
    ada = con.execute(
        "SELECT country_code FROM dim_policyholder WHERE policyholder_id = 'PH001' ORDER BY effective_from"
    ).fetchall()
    assert ada == [("US",), ("GB",), ("FR",)]
    assert con.execute("SELECT COUNT(*) FROM dim_policyholder WHERE policyholder_id = 'PH005'").fetchone() == (1,)
    dupes = con.execute("SELECT COUNT(*) - COUNT(DISTINCT premium_id) FROM fact_premium").fetchone()
    assert dupes == (0,)
    logged = con.execute("SELECT decision FROM dq_schema_drift ORDER BY decision").fetchall()
    assert logged == [("block",), ("warn",)]
    con.close()


def test_next_day_keeps_history_and_replays_safely(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    _inbox(tmp_path, data_dir, ("policyholder_changes.csv", "claim_cdc_1.csv"))
    _run(tmp_path, data_dir, rules_path, "day-1")
    con = connect(tmp_path / "warehouse.duckdb")
    versions = con.execute("SELECT COUNT(*) FROM dim_policyholder").fetchone()
    con.close()

    _inbox(tmp_path, data_dir, ("policyholder_changes.csv", "claim_cdc_1.csv"))
    report = _run(tmp_path, data_dir, rules_path, "day-2")
    merge = report["policyholder_changes"][0]
    assert (merge["inserted"], merge["closed"]) == (0, 0)
    replay = report["claim_cdc"][0]
    assert (replay["applied"], replay["deleted"]) == (0, 0)

    con = connect(tmp_path / "warehouse.duckdb")
    assert con.execute("SELECT COUNT(*) FROM dim_policyholder").fetchone() == versions
    con.close()

    empty = _run(tmp_path, data_dir, rules_path, "day-3")
    assert empty["policyholder_changes"] == [] and empty["claim_cdc"] == [] and empty["premiums"] == []


def test_premium_only_inbox_files_its_result(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    inbox = _inbox(tmp_path, data_dir, ("premiums_drift_added.csv", "premiums_drift_types.csv"))
    report = _run(tmp_path, data_dir, rules_path, "day-1")

    assert report["policyholder_changes"] == [] and report["claim_cdc"] == []
    added, mistyped = report["premiums"]
    assert (added["file"], added["decision"]) == ("premiums_drift_added.csv", "warn")
    assert added["premium_rows"] > 0
    assert (mistyped["file"], mistyped["decision"]) == ("premiums_drift_types.csv", "block")
    assert mistyped["reason"]
    assert not list(inbox.glob("*.csv"))
    assert (inbox / "processed" / "day-1" / "premiums_drift_added.csv").exists()
    assert (inbox / "rejected" / "day-1" / "premiums_drift_types.csv").exists()


def test_command_line_runs_the_load(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    from warehouse.daily import main

    inbox = _inbox(tmp_path, data_dir, ("policyholder_changes.csv", "claim_cdc_1.csv"))
    db = tmp_path / "warehouse.duckdb"
    argv = ["--db", str(db), "--inbox", str(inbox), "--batch-id", "cli-1"]
    argv += ["--data-dir", str(data_dir), "--rules", str(rules_path)]
    main(argv)

    assert not list(inbox.glob("*.csv"))
    assert (inbox / "processed" / "cli-1" / "policyholder_changes.csv").exists()
    assert (inbox / "processed" / "cli-1" / "claim_cdc_1.csv").exists()
    con = connect(db)
    assert scd2_overlap_count(con, "dim_policyholder", "policyholder_id") == 0
    con.close()
