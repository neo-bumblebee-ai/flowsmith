"""The committed hard-tier summary and chart must match the result files in docs/live/hard-tier."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_hard_tier", ROOT / "scripts" / "build_hard_tier.py")
assert _spec and _spec.loader
build_hard_tier = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_hard_tier)


def test_committed_summary_and_chart_are_current() -> None:
    summary = build_hard_tier.summarise()
    hint = "run: uv run python scripts/build_hard_tier.py"
    assert json.loads((ROOT / "docs" / "hard-tier.json").read_text(encoding="utf-8")) == summary, hint
    assert (ROOT / "docs" / "img" / "hard-tier.svg").read_text(encoding="utf-8") == build_hard_tier.chart(summary), hint


def test_every_counted_run_hid_the_tests_from_dev() -> None:
    runs, _ = build_hard_tier.load_runs()
    assert runs
    assert all(run["tests_visible"] is False for run in runs)


def test_readme_quotes_the_summary() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for model in build_hard_tier.summarise()["models"]:
        row = f"| {model['label']} | {model['passed']}/{model['runs']} | {model['first_attempt']}/{model['runs']} |"
        assert row in readme, row
