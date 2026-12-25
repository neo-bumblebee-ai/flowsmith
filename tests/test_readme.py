"""The README's offline eval table must match the recorded run."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_matches_recorded_eval() -> None:
    recorded = json.loads((ROOT / "docs" / "eval-results.json").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert recorded["pass_rate"] in readme
    assert str(recorded["total_steps"]) in readme
    assert "FlowSmith" in readme
    assert "software factory" not in readme.lower()
    for spec in recorded["specs"]:
        row = f"| {spec['id']} | pass | {spec['iterations']} | {spec['steps']} | 0 |"
        assert row in readme
        assert spec["passed"] is True
