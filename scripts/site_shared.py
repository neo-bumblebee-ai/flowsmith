"""The parts every published page shares: one stylesheet and one masthead.

Each page is a single self-contained file, so the stylesheet is inlined and nothing is fetched.
"""

from __future__ import annotations

from pathlib import Path

CSS = Path(__file__).with_name("site.css")
REPO = "https://github.com/neo-bumblebee-ai/flowsmith"
DASHBOARD = "https://northwind.tail6ad8f5.ts.net"
PAGES = (
    ("home", "", "Benchmark"),
    ("explorer", "explorer/", "Runs"),
    ("graph", "graph/", "Graph"),
    ("report", "report/", "Report"),
)


def css() -> str:
    return CSS.read_text(encoding="utf-8").strip()


def masthead(active: str) -> str:
    """The top bar. Links are relative, so the pages work from a folder as well as from the site."""
    base = "./" if active == "home" else "../"
    links = "".join(
        f'<a href="{base}{path}"' + (' aria-current="page"' if key == active else "") + f">{label}</a>"
        for key, path, label in PAGES
    )
    return (
        f'<header class="mast"><div class="mast-in"><a class="brand" href="{base}"><i></i>FlowSmith</a>'
        f'<nav class="nav" aria-label="Site">{links}<a class="out" href="{REPO}">GitHub</a></nav></div></header>'
    )


def fill(template: str, active: str) -> str:
    """Put the shared stylesheet and masthead into a page template."""
    return template.replace("/*__SITE_CSS__*/", css()).replace("<!--__MASTHEAD__-->", masthead(active))
