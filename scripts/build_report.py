"""Build the warehouse report page from the reporting marts (no model calls, no cost).

Runs the sample daily load in a temp folder, refreshes the marts, and writes the export and
a self-contained page that shows it.

    uv run python scripts/build_report.py            write docs/report/data.json and index.html
    uv run python scripts/build_report.py --check    exit 1 if the committed report is stale
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
sys.path.insert(0, str(NORTHWIND))

from warehouse.daily import DEMO_INBOX, run_daily  # noqa: E402
from warehouse.reporting import build_reports, export_report  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402

OUT_JSON = ROOT / "docs" / "report" / "data.json"
OUT_HTML = ROOT / "docs" / "report" / "index.html"
TEMPLATE = Path(__file__).resolve().parent / "report_template.html"
BATCH_ID = "2024-12-31"


def build() -> tuple[str, str]:
    """Return the report JSON text and the page HTML."""
    with tempfile.TemporaryDirectory(prefix="northwind-report-") as tmp:
        work = Path(tmp)
        inbox = work / "inbox"
        inbox.mkdir()
        for name in DEMO_INBOX:
            shutil.copy(NORTHWIND / "data" / name, inbox / name)
        db = work / "northwind.duckdb"
        run_daily(
            db,
            NORTHWIND / "data",
            BATCH_ID,
            rules_path=NORTHWIND / "dq" / "rules.yaml",
            outbox=work / "outbox",
            inbox=inbox,
            notifiers=[],
        )
        con = connect(db)
        try:
            build_reports(con)
            report = export_report(con)
        finally:
            con.close()
    data = json.dumps(report, indent=2, default=str, sort_keys=True) + "\n"
    inline = json.dumps(report, default=str, sort_keys=True).replace("</", "<\\/")
    return data, TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", inline)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed report is stale")
    args = parser.parse_args(argv)
    data, html = build()
    if args.check:
        stale = [
            str(path.relative_to(ROOT))
            for path, text in ((OUT_JSON, data), (OUT_HTML, html))
            if not path.is_file() or path.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("stale: " + ", ".join(stale) + ". Run: uv run python scripts/build_report.py")
            return 1
        print("report: current")
        return 0
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(data, encoding="utf-8")
    OUT_HTML.write_text(html, encoding="utf-8")
    print(f"wrote {OUT_JSON.relative_to(ROOT)} and {OUT_HTML.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
