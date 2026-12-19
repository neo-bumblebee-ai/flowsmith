"""Render a live results file as an SVG bar chart of cost and wall time per spec.

Usage: python scripts/plot_live_results.py docs/live/claude-code-claude-opus-5-5.json docs/img/live-results.svg
Standard library only.
"""

from __future__ import annotations

import json
import sys
from html import escape
from pathlib import Path

ROW_H = 34
LABEL_W = 190
BAR_W = 300
GAP = 110
TOP = 70
PASS = "#2f855a"
FAIL = "#c53030"
TIME = "#4a6fa5"
INK = "#1a202c"
MUTED = "#718096"


def render(results: dict) -> str:
    specs = results["specs"]
    max_cost = max(s["cost_usd"] for s in specs) or 1.0
    max_time = max(s["wall_time_s"] for s in specs) or 1.0
    width = LABEL_W + 2 * BAR_W + GAP + 70
    height = TOP + ROW_H * len(specs) + 50
    cost_x = LABEL_W
    time_x = LABEL_W + BAR_W + GAP
    title = (
        f"FlowSmith live eval: {results['pass_rate']} passed, "
        f"${results['total_cost_usd']:.2f} total ({results['provider']}/{results['model']})"
    )
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="-apple-system, Segoe UI, sans-serif" font-size="13">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="16" y="28" font-size="16" font-weight="600" fill="{INK}">{escape(title)}</text>',
        f'<text x="{cost_x}" y="56" fill="{MUTED}">Cost per spec (USD, list price)</text>',
        f'<text x="{time_x}" y="56" fill="{MUTED}">Wall time per spec (s)</text>',
    ]
    for i, spec in enumerate(specs):
        y = TOP + i * ROW_H
        color = PASS if spec["passed"] else FAIL
        mark = "pass" if spec["passed"] else "fail"
        cost_len = BAR_W * spec["cost_usd"] / max_cost
        time_len = BAR_W * spec["wall_time_s"] / max_time
        out += [
            f'<text x="{LABEL_W - 10}" y="{y + 17}" text-anchor="end" fill="{INK}">{escape(spec["id"])}</text>',
            f'<rect x="{cost_x}" y="{y + 4}" width="{cost_len:.1f}" height="18" rx="3" fill="{color}"/>',
            f'<text x="{cost_x + cost_len + 6:.1f}" y="{y + 17}" fill="{INK}">${spec["cost_usd"]:.2f} {mark}</text>',
            f'<rect x="{time_x}" y="{y + 4}" width="{time_len:.1f}" height="18" rx="3" fill="{TIME}"/>',
            f'<text x="{time_x + time_len + 6:.1f}" y="{y + 17}" fill="{INK}">{spec["wall_time_s"]:.0f}s</text>',
        ]
    note = f"Commit {results.get('commit', '?')}. Each spec: one Dev attempt, graded by hidden reference tests."
    out.append(f'<text x="16" y="{height - 18}" fill="{MUTED}">{escape(note)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    results = json.loads(Path(argv[1]).read_text())
    Path(argv[2]).write_text(render(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
