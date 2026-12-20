"""Summarise the hard-tier model comparison and draw its chart.

Reads every result file in ``docs/live/hard-tier`` (one file per model and round, named
``<model>_r<round>.json``, with ``_retry`` files for runs that stopped before Dev wrote any
code), and writes ``docs/hard-tier.json`` and ``docs/img/hard-tier.svg``. No model is called.

    uv run python scripts/build_hard_tier.py           write both files
    uv run python scripts/build_hard_tier.py --check   fail if they are out of date
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "live" / "hard-tier"
SUMMARY = ROOT / "docs" / "hard-tier.json"
CHART = ROOT / "docs" / "img" / "hard-tier.svg"
SPECS = ("earned_premium", "scd2_backdated", "loss_triangle")
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
LABELS = {"claude-haiku-5-5": "Haiku 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-opus-5-5": "Opus 5.5"}
NAME = re.compile(r"^(?P<model>claude-[a-z]+-\d+-\d+)_r(?P<round>\d+)(?P<retry>_retry\d*)?\.json$")


def _planner_error(row: dict) -> bool:
    """True when the run stopped before Dev's first attempt, so it says nothing about the code."""
    return int(row.get("dev_attempts") or 0) == 0 and not row.get("passed")


def _grade(row: dict) -> tuple[int, int]:
    found = re.match(r"(\d+) passed, (\d+) failed", str(row.get("grade") or ""))
    if not found:
        return 0, 0
    return int(found.group(1)), int(found.group(1)) + int(found.group(2))


def load_runs() -> tuple[list[dict], int]:
    """One record per model, round and spec. A retry file replaces a planner error."""
    chosen: dict[tuple[str, int, str], dict] = {}
    planner_errors = 0
    for path in sorted(SOURCE.glob("*.json")):
        found = NAME.match(path.name)
        if not found:
            raise SystemExit(f"{path.name} does not match <model>_r<round>[_retry].json")
        model, number = found.group("model"), int(found.group("round"))
        for row in json.loads(path.read_text(encoding="utf-8"))["specs"]:
            if row["id"] not in SPECS:
                continue
            if row.get("tests_visible") is not False:
                raise SystemExit(f"{path.name}: {row['id']} was not run with hidden tests")
            key = (model, number, row["id"])
            if key in chosen and _planner_error(chosen[key]):
                planner_errors += 1
            elif key in chosen:
                raise SystemExit(f"{path.name}: {row['id']} already has a graded run in round {number}")
            chosen[key] = {**row, "round": number, "arm": model, "file": path.name}
    return [chosen[key] for key in sorted(chosen)], planner_errors


def summarise() -> dict:
    runs, planner_errors = load_runs()
    models = []
    for model in MODELS:
        mine = [run for run in runs if run["arm"] == model]
        if not mine:
            continue
        passed = [run for run in mine if run["passed"]]
        first = [run for run in passed if run["dev_attempts"] == 1]
        cost = sum(run["cost_usd"] for run in mine)
        tests = [_grade(run) for run in mine]
        per_spec = {}
        for spec in SPECS:
            rows = [run for run in mine if run["id"] == spec]
            per_spec[spec] = {
                "runs": len(rows),
                "passed": sum(1 for run in rows if run["passed"]),
                "first_attempt": sum(1 for run in rows if run["passed"] and run["dev_attempts"] == 1),
                "attempts": [run["dev_attempts"] for run in rows],
            }
        models.append(
            {
                "model": model,
                "label": LABELS[model],
                "runs": len(mine),
                "passed": len(passed),
                "first_attempt": len(first),
                "pass_rate": round(len(passed) / len(mine), 4),
                "first_attempt_rate": round(len(first) / len(mine), 4),
                "hidden_tests_passed": sum(item[0] for item in tests),
                "hidden_tests": sum(item[1] for item in tests),
                "cost_usd": round(cost, 2),
                "cost_per_run_usd": round(cost / len(mine), 3),
                "cost_per_pass_usd": round(cost / len(passed), 3) if passed else None,
                "mean_wall_time_s": round(sum(run["wall_time_s"] for run in mine) / len(mine)),
                "specs": per_spec,
            }
        )
    return {
        "specs": list(SPECS),
        "settings": "tests hidden from Dev, every role on the model, 3 Dev attempts, 3 USD cap per spec",
        "planner_errors_rerun": planner_errors,
        "total_cost_usd": round(sum(run["cost_usd"] for run in runs), 2),
        "models": models,
    }


# ---------------------------------------------------------------- chart
WIDTH, HEIGHT = 760, 430
LEFT, RIGHT, TOP, BOTTOM = 70, 30, 104, 56
INK, MUTED, GRID, AXIS, BLUE, PALE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0", "#84b9f3"
FONT = "font-family=\"-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif\""


def _text(x: float, y: float, body: str, *, size: int = 12, fill: str = MUTED, anchor: str = "start", bold=False):
    weight = ' font-weight="600"' if bold else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}"{weight}>{body}</text>'
    )


def chart(summary: dict) -> str:
    """Pass rate against cost per spec, one labelled point per model. Cost is on a log scale."""
    models = summary["models"]
    low, high = 0.03, 6.0
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x_of(cost: float) -> float:
        span = math.log10(high) - math.log10(low)
        return LEFT + (math.log10(min(max(cost, low), high)) - math.log10(low)) / span * plot_w

    def y_of(rate: float) -> float:
        return TOP + (1 - rate) * plot_h

    runs = models[0]["runs"] if models else 0
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}" '
        f'role="img" aria-label="Hard tier: pass rate against cost per spec for three Claude models" {FONT}>',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#ffffff"/>',
        _text(LEFT - 46, 26, "Hard tier: pass rate against cost", size=16, fill=INK, bold=True),
        _text(
            LEFT - 46,
            46,
            f"Three specs, tests hidden from the coder, {runs} runs per model. "
            "Solid: passed within 3 attempts. Pale: passed first try.",
        ),
    ]
    for rate in (0, 0.25, 0.5, 0.75, 1.0):
        y = y_of(rate)
        colour = AXIS if rate == 0 else GRID
        out.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{WIDTH - RIGHT}" y2="{y:.1f}" stroke="{colour}" stroke-width="1"/>'
        )
        out.append(_text(LEFT - 10, y + 4, f"{round(rate * 100)}%", anchor="end"))
    for cost in (0.05, 0.1, 0.25, 0.5, 1, 2, 5):
        x = x_of(cost)
        out.append(f'<line x1="{x:.1f}" y1="{TOP + plot_h}" x2="{x:.1f}" y2="{TOP + plot_h + 5}" stroke="{AXIS}"/>')
        out.append(_text(x, TOP + plot_h + 20, f"${cost:g}", anchor="middle"))
    out.append(_text(LEFT + plot_w / 2, HEIGHT - 10, "Cost per spec, USD at list price (log scale)", anchor="middle"))
    for model in models:
        x = x_of(model["cost_per_run_usd"])
        y_all, y_first = y_of(model["pass_rate"]), y_of(model["first_attempt_rate"])
        tip = (
            f"{model['label']}: {model['passed']}/{model['runs']} passed, "
            f"{model['first_attempt']}/{model['runs']} first try, ${model['cost_per_run_usd']:.2f} per spec"
        )
        if abs(y_all - y_first) > 1:
            out.append(
                f'<line x1="{x:.1f}" y1="{y_first:.1f}" x2="{x:.1f}" y2="{y_all:.1f}" '
                f'stroke="{PALE}" stroke-width="2"/>'
            )
        out.append(
            f'<circle cx="{x:.1f}" cy="{y_first:.1f}" r="6" fill="{PALE}" stroke="#ffffff" stroke-width="2">'
            f"<title>{tip}</title></circle>"
        )
        out.append(
            f'<circle cx="{x:.1f}" cy="{y_all:.1f}" r="7" fill="{BLUE}" stroke="#ffffff" stroke-width="2">'
            f"<title>{tip}</title></circle>"
        )
        out.append(_text(x, y_all - 34, model["label"], size=13, fill=INK, anchor="middle", bold=True))
        out.append(_text(x, y_all - 18, f"${model['cost_per_run_usd']:.2f} per spec", anchor="middle"))
        if model["first_attempt"] == model["passed"]:
            out.append(_text(x + 13, y_all + 4, f"{model['passed']}/{model['runs']} passed, all first try"))
        else:
            out.append(_text(x + 13, y_all + 4, f"{model['passed']}/{model['runs']} passed"))
            out.append(_text(x + 12, y_first + 4, f"{model['first_attempt']}/{model['runs']} first try"))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when the committed files are out of date")
    args = parser.parse_args()
    summary = summarise()
    summary_text = json.dumps(summary, indent=2) + "\n"
    chart_text = chart(summary)
    if args.check:
        stale = [
            path.relative_to(ROOT).as_posix()
            for path, text in ((SUMMARY, summary_text), (CHART, chart_text))
            if not path.is_file() or path.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("hard tier: out of date: " + ", ".join(stale), file=sys.stderr)
            return 1
        print("hard tier: current")
        return 0
    SUMMARY.write_text(summary_text, encoding="utf-8")
    CHART.write_text(chart_text, encoding="utf-8")
    for model in summary["models"]:
        print(
            f"{model['label']}: {model['passed']}/{model['runs']} passed, {model['first_attempt']} first try, "
            f"${model['cost_per_run_usd']:.2f} per spec"
        )
    print(f"wrote {SUMMARY.relative_to(ROOT)} and {CHART.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
