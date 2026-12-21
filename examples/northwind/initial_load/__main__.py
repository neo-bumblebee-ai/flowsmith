"""Command line for the one-time history load. See ``initial_load`` for what the modes do."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from initial_load import MODES, initial_load


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Run the Northwind one-time history load.")
    parser.add_argument("--mode", choices=MODES, default="row", help="row: one row at a time. bulk: one join per feed.")
    parser.add_argument("--db", type=Path, help="DuckDB file")
    parser.add_argument("--data-dir", type=Path, default=root / "data", help="folder of full extracts")
    parser.add_argument("--batch-id", default="initial")
    parser.add_argument("--rules", type=Path, default=root / "dq" / "rules.yaml")
    parser.add_argument("--demo", action="store_true", help="a fresh warehouse in a temp dir")
    args = parser.parse_args(argv)
    if args.demo:
        args.db = Path(tempfile.mkdtemp(prefix="northwind-initial-")) / "northwind.duckdb"
    if args.db is None:
        parser.error("--db is required unless --demo is set")
    result = initial_load(
        args.db,
        args.data_dir,
        args.batch_id,
        mode=args.mode,
        rules_path=args.rules,
        outbox=args.db.parent / "outbox",
        notifiers=[],
    )
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
