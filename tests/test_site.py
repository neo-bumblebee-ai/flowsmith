"""The published pages must match the committed results and share one masthead."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGES = {
    "home": "index.html",
    "explorer": "explorer/index.html",
    "graph": "graph/index.html",
    "report": "report/index.html",
}


def _script(name: str):
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_front_page_is_current() -> None:
    html = _script("build_site").build()
    assert (ROOT / "docs" / "index.html").read_text(encoding="utf-8") == html, (
        "run: uv run python scripts/build_site.py"
    )


def test_front_page_numbers_come_from_the_records() -> None:
    import json

    hard = json.loads((ROOT / "docs" / "hard-tier.json").read_text(encoding="utf-8"))
    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    for model in hard["models"]:
        assert f"${model['cost_per_run_usd']:.2f}" in html
        assert f"{model['passed']}<span>/{model['runs']}</span>" in html


def test_first_twelve_grid_comes_from_the_records() -> None:
    import json

    page = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    for model in ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"):
        record = json.loads((ROOT / "docs" / "live" / f"claude-code-{model}_hidden-first12.json").read_text("utf-8"))
        assert len(record["specs"]) == 12 and not any(spec["tests_visible"] for spec in record["specs"])
        passed = sum(spec["passed"] for spec in record["specs"])
        assert record["pass_rate"] == f"{passed}/12"
        assert f'<td class="m">{passed}/12</td>' in page
        assert f'<td class="m">${record["total_cost_usd"]:,.2f}</td>' in page


@pytest.mark.parametrize("key", PAGES)
def test_page_is_self_contained_with_the_shared_masthead(key: str) -> None:
    shared = _script("site_shared")
    html = (ROOT / "docs" / PAGES[key]).read_text(encoding="utf-8")
    assert shared.masthead(key) in html
    assert shared.css() in html
    assert "<script src" not in html and "<link" not in html
    unfilled = re.search(r"__(DATA|SITE_CSS|MASTHEAD)__|\{\{[A-Z_]+\}\}", html)
    assert not unfilled, "a template placeholder was left unfilled"
