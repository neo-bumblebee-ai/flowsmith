"""The project graph must stay consistent with the catalog, reference code and results."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_graph", ROOT / "scripts" / "build_graph.py")
assert _spec and _spec.loader
build_graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_graph)


def test_graph_has_no_wiring_problems() -> None:
    assert build_graph.check(build_graph.build()) == []


def test_committed_graph_is_current() -> None:
    committed = json.loads((ROOT / "docs" / "graph.json").read_text())
    assert committed == build_graph.build(), "run: uv run python scripts/build_graph.py"


def test_impact_reaches_dependent_specs() -> None:
    touched = build_graph.impact(build_graph.build(), "warehouse/dims.py")
    assert "spec:conformed_dimensions" in touched
    assert "spec:facts_and_late_arrivals" in touched  # imports dims.lookup_as_of
