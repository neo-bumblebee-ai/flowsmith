"""The committed warehouse report must match what the warehouse produces from the generated book."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_report", ROOT / "scripts" / "build_report.py")
assert _spec and _spec.loader
build_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_report)


def test_committed_report_is_current() -> None:
    data, html = build_report.build()
    hint = "run: uv run python scripts/build_report.py"
    assert (ROOT / "docs" / "report" / "data.json").read_text(encoding="utf-8") == data, hint
    assert (ROOT / "docs" / "report" / "index.html").read_text(encoding="utf-8") == html, hint


def test_report_page_is_self_contained() -> None:
    _, html = build_report.build()
    assert "__DATA__" not in html
    assert "<script src" not in html and "<link" not in html


def test_every_reconciliation_ties() -> None:
    """The controls on the page compare independent totals. None may break."""
    import json
    from decimal import Decimal

    report = json.loads(build_report.build()[0])
    controls = list(report["controls"])
    for currency in report["currencies"]:
        controls += report["by_currency"][currency]["controls"]
    assert len(controls) >= 3 + 4 * len(report["currencies"])
    for control in controls:
        left, right = Decimal(str(control["left"])), Decimal(str(control["right"]))
        allowed = abs(right) * Decimal(control.get("tolerance", "0"))
        assert abs(left - right) <= allowed, control["name"]


def test_book_is_the_size_the_page_claims() -> None:
    import json

    delivered = json.loads(build_report.build()[0])["delivered"]
    assert delivered["policies"] >= 1000 and delivered["premiums"] >= 9000 and delivered["claims"] >= 2000
