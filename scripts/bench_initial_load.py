"""Time the one-time history load both ways, on books of growing size.

Writes ``docs/initial-load.json``. Where both modes run on one book, every table is compared
and the script fails if any row differs. The times are from one machine and are a record, not a
test: nothing checks them, and the row counts are the part that anyone can reproduce.

    uv run python scripts/bench_initial_load.py                # 1x, 10x and 100x the report's book
    uv run python scripts/bench_initial_load.py --row-up-to 1  # skip the slow 10x row load
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
sys.path.insert(0, str(NORTHWIND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import northwind_book as nb  # noqa: E402
from initial_load import initial_load  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402

OUT = ROOT / "docs" / "initial-load.json"
FEEDS = ("premiums", "claims", "credit_decisions", "exposure_month")
CLOCK = {"batch_control": "EXCLUDE (started_at, finished_at)"}
MAX_BUYERS = 8000  # buyer ids from BY9000 up are kept for the planted bad rows


def tables(db: Path) -> dict[str, list[tuple]]:
    """Every table as sorted rows, without the wall-clock columns."""
    con = connect(db)
    try:
        names = [
            row[0] for row in con.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()
        ]
        return {
            name: sorted(con.execute(f'SELECT * {CLOCK.get(name, "")} FROM "{name}"').fetchall(), key=repr)
            for name in names
        }
    finally:
        con.close()


def _time(work: Path, data: Path, mode: str, repeats: int) -> tuple[float, Path]:
    seconds, db = [], work / "unused"
    for attempt in range(repeats):
        db = work / f"{mode}-{attempt}" / "northwind.duckdb"
        db.parent.mkdir(parents=True)
        started = time.perf_counter()
        initial_load(
            db,
            data,
            "initial",
            mode=mode,
            rules_path=NORTHWIND / "dq" / "rules.yaml",
            outbox=db.parent / "outbox",
            notifiers=[],
        )
        seconds.append(time.perf_counter() - started)
    return statistics.median(seconds), db


def measure(factor: int, *, with_row: bool) -> dict:
    book = nb.Book(
        policyholders=nb.N_POLICYHOLDERS * factor,
        policies=nb.N_POLICIES * factor,
        buyers=min(nb.N_BUYERS * factor, MAX_BUYERS),
    )
    with tempfile.TemporaryDirectory(prefix="northwind-bench-") as tmp:
        work = Path(tmp)
        staged = nb.write_extracts(book, work / "data", nb.BATCH_DAYS[0])
        bulk_seconds, bulk_db = _time(work, work / "data", "bulk", 3)
        result = {
            "factor": factor,
            "policies": staged["policies"],
            "feed_rows": {feed: staged[feed] for feed in FEEDS},
            "rows": sum(staged[feed] for feed in FEEDS),
            "bulk_seconds": round(bulk_seconds, 2),
            "row_seconds": None,
            "tables_compared": 0,
        }
        if with_row:
            row_seconds, row_db = _time(work, work / "data", "row", 1)
            row, bulk = tables(row_db), tables(bulk_db)
            differing = [name for name in row if row[name] != bulk.get(name)]
            if differing or list(row) != list(bulk):
                raise SystemExit(f"{factor}x: the two modes disagree on {', '.join(differing) or 'the table list'}")
            result["row_seconds"] = round(row_seconds, 2)
            result["tables_compared"] = len(row)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scale", type=int, nargs="+", default=[1, 10, 100], help="multiples of the report's book")
    parser.add_argument("--row-up-to", type=int, default=10, help="largest scale to also load a row at a time")
    args = parser.parse_args(argv)
    runs = []
    for factor in args.scale:
        run = measure(factor, with_row=factor <= args.row_up_to)
        runs.append(run)
        print(json.dumps(run), flush=True)
    record = {
        "machine": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "duckdb": duckdb.__version__,
        "bulk_repeats": 3,
        "runs": runs,
    }
    OUT.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
