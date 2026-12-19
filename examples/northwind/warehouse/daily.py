"""One automated daily load: the core batch, then every file that landed in the inbox.

Order matters and is fixed:

1. Core batch (``run_batch``). The first run builds the dimensions from full extracts;
   later runs keep them, so merged history is never overwritten.
2. ``policyholder_changes*.csv``: SCD2 merge into ``dim_policyholder``.
3. ``claim_cdc*.csv``: CDC events applied to ``fact_claim_current``, in file-name order.
4. ``premiums*.csv``: schema-drift gate, then an incremental premium batch.
   A blocked file moves to ``inbox/rejected/<batch_id>`` and the run carries on.

A processed file moves to ``inbox/processed/<batch_id>``, so tomorrow's run does not see it again.
Every step is also safe to replay on its own.

    python -m warehouse.daily --db runs/northwind.duckdb --inbox inbox --batch-id 2024-12-31
    python -m warehouse.daily --demo     # a fresh warehouse and a sample inbox in a temp dir
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from warehouse.cdc import apply_cdc
from warehouse.pipeline import run_batch
from warehouse.quarantine import Notifier
from warehouse.scd2_merge import merge_scd2
from warehouse.schema_drift import SchemaBlocked, load_with_drift
from warehouse.sqlutil import connect, table_exists

PREMIUM_TYPES = {
    "premium_id": "VARCHAR",
    "policy_id": "VARCHAR",
    "posted_at": "DATE",
    "written_amount": "DECIMAL(18,2)",
    "earned_amount": "DECIMAL(18,2)",
    "currency_code": "VARCHAR",
}
PREMIUM_REQUIRED = {"premium_id", "policy_id", "posted_at", "written_amount"}
DEMO_INBOX = (
    "policyholder_changes.csv",
    "claim_cdc_1.csv",
    "claim_cdc_2.csv",
    "premiums_drift_added.csv",
    "premiums_drift_types.csv",
)


def _move(path: Path, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(folder / path.name))


def _has_dimensions(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    con = connect(db_path)
    try:
        return table_exists(con, "dim_policyholder")
    finally:
        con.close()


def run_daily(
    db_path: Path,
    data_dir: Path,
    batch_id: str,
    *,
    rules_path: Path,
    outbox: Path,
    inbox: Path,
    notifiers: list[Notifier] | None = None,
) -> dict[str, object]:
    """Run the core batch, then apply the inbox. Return what each step did."""
    processed, rejected = inbox / "processed" / batch_id, inbox / "rejected" / batch_id
    core = run_batch(
        db_path,
        data_dir,
        batch_id,
        rules_path=rules_path,
        outbox=outbox,
        rebuild_dims=not _has_dimensions(db_path),
        notifiers=notifiers,
    )
    report: dict[str, object] = {"batch_id": batch_id, "core_premium_rows": core["premium_rows"]}

    merges: list[dict[str, object]] = []
    for path in sorted(inbox.glob("policyholder_changes*.csv")):
        con = connect(db_path)
        try:
            con.execute(
                "CREATE OR REPLACE TABLE stg_policyholder_changes AS SELECT * FROM read_csv_auto(?, header=true)",
                [str(path)],
            )
            counts = merge_scd2(
                con,
                dest="dim_policyholder",
                key="policyholder_id",
                attrs=["name", "country_code"],
                sk="policyholder_sk",
                changes="stg_policyholder_changes",
            )
        finally:
            con.close()
        merges.append({"file": path.name, **counts})
        _move(path, processed)
    report["policyholder_changes"] = merges

    cdc: list[dict[str, object]] = []
    for path in sorted(inbox.glob("claim_cdc*.csv")):
        con = connect(db_path)
        try:
            con.execute(
                "CREATE OR REPLACE TABLE stg_claim_cdc AS "
                "SELECT * FROM read_csv_auto(?, header=true, all_varchar=true)",
                [str(path)],
            )
            counts = apply_cdc(con, batch_id)
        finally:
            con.close()
        cdc.append({"file": path.name, **counts})
        _move(path, processed)
    report["claim_cdc"] = cdc

    premiums: list[dict[str, object]] = []
    for number, path in enumerate(sorted(inbox.glob("premiums*.csv")), start=1):
        con = connect(db_path)
        try:
            checked = load_with_drift(
                con,
                "stg_incoming_premium_checked",
                path,
                PREMIUM_TYPES,
                required=PREMIUM_REQUIRED,
                batch_id=batch_id,
            )
            processed.mkdir(parents=True, exist_ok=True)
            normalized = processed / f"{path.stem}.normalized.csv"
            target = str(normalized).replace("'", "''")
            con.execute(f"COPY stg_incoming_premium_checked TO '{target}' (HEADER, DELIMITER ',')")
        except SchemaBlocked as exc:
            premiums.append({"file": path.name, "decision": "block", "reason": str(exc)})
            _move(path, rejected)
            continue
        finally:
            con.close()
        loaded = run_batch(
            db_path,
            data_dir,
            f"{batch_id}-premiums-{number}",
            rules_path=rules_path,
            outbox=outbox,
            rebuild_dims=False,
            incoming_premiums=normalized,
            notifiers=notifiers,
        )
        premiums.append({"file": path.name, "decision": checked["decision"], "premium_rows": loaded["premium_rows"]})
        _move(path, processed)
    report["premiums"] = premiums
    return report


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Run the Northwind daily load.")
    parser.add_argument("--db", type=Path, help="DuckDB file")
    parser.add_argument("--inbox", type=Path, help="folder where new files land")
    parser.add_argument("--batch-id", default="daily")
    parser.add_argument("--data-dir", type=Path, default=root / "data")
    parser.add_argument("--rules", type=Path, default=root / "dq" / "rules.yaml")
    parser.add_argument("--demo", action="store_true", help="fresh warehouse and sample inbox in a temp dir")
    args = parser.parse_args(argv)
    if args.demo:
        work = Path(tempfile.mkdtemp(prefix="northwind-daily-"))
        args.db, args.inbox = work / "northwind.duckdb", work / "inbox"
        args.inbox.mkdir()
        for name in DEMO_INBOX:
            shutil.copy(args.data_dir / name, args.inbox / name)
    if args.db is None or args.inbox is None:
        parser.error("--db and --inbox are required unless --demo is set")
    report = run_daily(
        args.db,
        args.data_dir,
        args.batch_id,
        rules_path=args.rules,
        outbox=args.db.parent / "outbox",
        inbox=args.inbox,
        notifiers=[],
    )
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
