"""The code map and the run list must be current, and every link in the docs must lead somewhere."""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)


def _maps():
    spec = importlib.util.spec_from_file_location("build_maps", ROOT / "scripts" / "build_maps.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pages() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.md", "docs/*.html"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(path for path in set(listed.splitlines()) if (ROOT / path).is_file())


def _anchors(path: Path) -> set[str]:
    """The heading anchors GitHub gives a page."""
    found: set[str] = set()
    for heading in re.findall(r"^#+ (.*)$", _FENCE.sub("", path.read_text(encoding="utf-8")), re.MULTILINE):
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
        found.add(re.sub(r"[^\w\- ]", "", text).replace(" ", "-"))
    return found


def test_maps_are_current() -> None:
    maps = _maps()
    for path, text in ((maps.CODE_MAP, maps.code_map()), (maps.RECORDS, maps.records())):
        assert path.read_text(encoding="utf-8") == text, "run: make maps"


@pytest.mark.parametrize("page", _pages())
def test_links_lead_somewhere(page: str) -> None:
    source = ROOT / page
    text = source.read_text(encoding="utf-8")
    if page.endswith(".html"):
        links = re.findall(r'<a [^>]*?href="([^"$]+)"', text)
    else:
        links = re.findall(r"\]\(([^)\s]+)\)", _FENCE.sub("", text))
    own_site = "https://neo-bumblebee-ai.github.io/flowsmith/"
    own_files = re.compile(r"https://github\.com/neo-bumblebee-ai/flowsmith/(?:blob|tree)/main/")
    for link in links:
        path, _, anchor = link.partition("#")
        base = source.parent
        if path.startswith(own_site):
            base, path = ROOT / "docs", path.removeprefix(own_site) or "."
        elif own_files.match(path):
            base, path = ROOT, own_files.sub("", path)
        elif ":" in path:
            continue  # other sites are not checked, so the tests stay offline
        target = (base / path).resolve() if path else source
        assert target.exists(), f"{page} links to {link}"
        if anchor and target.suffix == ".md":
            assert anchor in _anchors(target), f"{page} links to {link}"


def test_every_doc_and_result_is_in_the_index() -> None:
    index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    listed = subprocess.run(["git", "ls-files", "docs"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    skipped = ("docs/img/", "docs/live/", "docs/README.md")
    for path in listed.splitlines():
        if not path.startswith(skipped) and path.endswith((".md", ".json")):
            assert f"({path.removeprefix('docs/')})" in index, f"{path} is not in docs/README.md"
