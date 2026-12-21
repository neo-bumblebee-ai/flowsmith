"""Build the site's front page from the committed results (no model calls, no cost).

Every number on the page is read from a file in ``docs/``, so the page cannot say something
the records do not.

    uv run python scripts/build_site.py            write docs/index.html
    uv run python scripts/build_site.py --check    exit 1 if the committed page is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

import site_shared as shared  # noqa: E402

from flowsmith.catalog import SCENARIOS  # noqa: E402

DOCS = ROOT / "docs"
OUT = DOCS / "index.html"
TEMPLATE = Path(__file__).with_name("site_template.html")
REPO = shared.REPO
ORDER = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
ROLES = (
    ("Riya", "Requirements", "Reads the spec and writes the business rules, grain and open questions."),
    ("Ava", "Architecture", "Reads only the requirements. Writes the design and a contract of modules and tables."),
    ("Dev", "Code", "Reads only the design and the contract. Writes the modules. Never sees the tests."),
    ("Tess", "Tests", "Runs the hidden tests and sends Dev a short summary of what failed. No model call."),
    ("Dex", "Deploy", "Starts only after Tess approves. Prepares the branch and the pull request text."),
    ("Leo", "Launch", "Loads the result into a local database and writes a go or no-go report."),
)


def _load(rel: str) -> dict:
    return json.loads((DOCS / rel).read_text(encoding="utf-8"))


def _usd(value: float) -> str:
    return f"${value:,.2f}"


def _chip(kind: str, text: str) -> str:
    mark = {"good": "✓ ", "crit": "✕ ", "warn": ""}.get(kind, "")
    return f'<span class="chip {kind}">{mark}{escape(text)}</span>'


def _models(hard: dict) -> str:
    """One card per model: passes, first-try passes, cost and time."""
    by_id = {model["model"]: model for model in hard["models"]}
    top = max(model["cost_per_run_usd"] for model in hard["models"])
    cards = []
    for model_id in ORDER:
        m = by_id[model_id]
        note = (
            "Every run passed on the first attempt."
            if m["first_attempt"] == m["runs"]
            else "Every run passed, some only after a retry."
            if m["passed"] == m["runs"]
            else f"{m['runs'] - m['passed']} of {m['runs']} runs never passed."
        )
        cards.append(
            f'<article class="model"><h3>{escape(m["label"])}</h3>'
            f'<div class="big">{m["passed"]}<span>/{m["runs"]}</span></div><p class="cap">runs passed</p>'
            f"<dl><div><dt>First try</dt><dd>{m['first_attempt']}/{m['runs']}</dd></div>"
            f"<div><dt>Cost per spec</dt><dd>{_usd(m['cost_per_run_usd'])}</dd></div>"
            f"<div><dt>Time per spec</dt><dd>{m['mean_wall_time_s'] // 60}m "
            f"{m['mean_wall_time_s'] % 60:02d}s</dd></div>"
            f"<div><dt>Hidden tests</dt><dd>{m['hidden_tests_passed']}/{m['hidden_tests']}</dd></div></dl>"
            f'<div class="track" title="Cost per spec against the most expensive model">'
            f'<i style="width:{m["cost_per_run_usd"] / top * 100:.1f}%"></i></div>'
            f'<p class="note">{note}</p></article>'
        )
    return "".join(cards)


def _rounds(hard: dict) -> str:
    """Per spec, per model: one square per round showing how many attempts the coder needed."""
    labels = {model["model"]: model["label"] for model in hard["models"]}
    runs: dict[tuple[str, str], list[dict]] = {}
    for model_id in ORDER:
        for path in sorted((DOCS / "live" / "hard-tier").glob(f"{model_id}_r*.json")):
            for spec in json.loads(path.read_text(encoding="utf-8"))["specs"]:
                runs.setdefault((spec["id"], model_id), []).append(spec)
    blocks = []
    for spec_id in hard["specs"]:
        rows = []
        for model_id in ORDER:
            cells, passed, first = [], 0, 0
            for run in runs[(spec_id, model_id)]:
                attempts = run["dev_attempts"]
                if not run["passed"]:
                    cells.append(
                        f'<i class="sq x" title="Failed after {attempts} attempts. {escape(run["grade"])}">✕</i>'
                    )
                    continue
                passed += 1
                first += attempts == 1
                kind = "a1" if attempts == 1 else "a2"
                cells.append(
                    f'<i class="sq {kind}" title="Passed on attempt {attempts}. {escape(run["grade"])}">{attempts}</i>'
                )
            total = len(cells)
            verdict = (
                "all first try"
                if first == total
                else f"{passed}/{total} passed"
                if passed < total
                else "passed, never first try"
                if first == 0
                else f"{first}/{total} first try"
            )
            rows.append(
                f'<div class="rrow"><span class="rm">{escape(labels[model_id])}</span>'
                f'<span class="sqs">{"".join(cells)}</span><span class="rv">{verdict}</span></div>'
            )
        blocks.append(
            f'<article class="card spec"><h3><code>{spec_id}</code></h3>'
            f'<p class="note">{escape(SCENARIOS[spec_id].title)}.</p>{"".join(rows)}</article>'
        )
    return "".join(blocks)


def _all_specs(record: dict) -> tuple[str, int, int]:
    rows, passed = [], 0
    for number, spec in enumerate(record["specs"], start=1):
        attempts = spec["dev_attempts"]
        if spec["passed"]:
            passed += 1
            result = _chip("good", "First try") if attempts == 1 else _chip("warn", f"Attempt {attempts}")
        else:
            result = _chip("crit", "Failed")
        good, bad = (int(part.split()[0]) for part in spec["grade"].split(","))
        rows.append(
            f'<tr><td class="n dim wide">{number:02d}</td><td class="id">{spec["id"]}</td><td>{result}</td>'
            f'<td class="n">{good}/{good + bad}</td><td class="n wide">{_usd(spec["cost_usd"])}</td></tr>'
        )
    return "".join(rows), passed, len(record["specs"])


def _mutation(mutation: dict) -> str:
    """One bar per module that let a planted bug through, weakest first, then a count of the clean ones."""
    rows, clean = [], 0
    modules = sorted(mutation["modules"].items(), key=lambda item: (item[1]["killed"] / item[1]["mutants"], item[0]))
    for name, module in modules:
        if module["killed"] == module["mutants"]:
            clean += 1
            continue
        rows.append(
            f'<div class="bar-row"><span class="lab"><code>{name}</code></span>'
            f'<div class="track"><i style="width:{module["killed"] / module["mutants"] * 100:.1f}%"></i></div>'
            f'<span class="val">{module["killed"]}/{module["mutants"]}</span></div>'
        )
    rows.append(f'<p class="note">{clean} more modules: every planted bug caught.</p>')
    return "".join(rows)


def _board(hard: dict) -> str:
    """The hero figure: one square per graded run, per model."""
    by_id = {model["model"]: model for model in hard["models"]}
    rows = []
    for model_id in ORDER:
        m = by_id[model_id]
        retried = m["passed"] - m["first_attempt"]
        squares = (
            '<i class="sq a1"></i>' * m["first_attempt"]
            + '<i class="sq a2"></i>' * retried
            + '<i class="sq x"></i>' * (m["runs"] - m["passed"])
        )
        rows.append(
            f'<div class="brow"><div><b>{escape(m["label"])}</b><span>{_usd(m["cost_per_run_usd"])} a spec</span></div>'
            f'<div class="sqs">{squares}</div></div>'
        )
    return "".join(rows)


def build() -> str:
    hard = _load("hard-tier.json")
    mutation = _load("mutation.json")
    everything = _load("live/claude-code-claude-haiku-5-5_hidden-all.json")
    report = _load("report/data.json")
    by_id = {model["model"]: model for model in hard["models"]}
    opus, sonnet, haiku = (by_id[model_id] for model_id in ORDER)
    spec_rows, spec_passed, spec_total = _all_specs(everything)
    runs = sum(model["runs"] for model in hard["models"])
    roles = "".join(
        f'<li><span class="step">{number}</span><div><b>{name}</b> <span class="dim">{job}</span>'
        f"<p>{text}</p></div></li>"
        for number, (name, job, text) in enumerate(ROLES, start=1)
    )
    values = {
        "SPECS": str(len(SCENARIOS)),
        "RUNS": str(runs),
        "MUTANTS": f"{mutation['mutants']:,}",
        "KILLED": f"{mutation['killed']:,}",
        "KILL_RATE": f"{mutation['kill_rate'] * 100:.0f}%",
        "SURVIVED": str(mutation["survived"]),
        "TOTAL_COST": _usd(hard["total_cost_usd"]),
        "MODELS": _models(hard),
        "ROUNDS": _rounds(hard),
        "OPUS_FIRST": f"{opus['first_attempt']} of {opus['runs']}",
        "OPUS_COST": _usd(opus["cost_per_run_usd"]),
        "SONNET_COST": _usd(sonnet["cost_per_run_usd"]),
        "HAIKU_COST": _usd(haiku["cost_per_run_usd"]),
        "HAIKU_PASSED": f"{haiku['passed']} of {haiku['runs']}",
        "HAIKU_FIRST": f"{haiku['first_attempt']}<span>/{haiku['runs']}</span>",
        "BOARD": _board(hard),
        "COST_RATIO": f"{opus['cost_per_run_usd'] / haiku['cost_per_run_usd']:.0f}",
        "ALL_ROWS": spec_rows,
        "ALL_PASSED": f"{spec_passed} of {spec_total}",
        "ALL_COST": _usd(everything["total_cost_usd"]),
        "MUTATION_ROWS": _mutation(mutation),
        "ROLES": roles,
        "BOOK_POLICIES": f"{report['delivered']['policies']:,}",
        "BOOK_PREMIUMS": f"{report['delivered']['premiums']:,}",
        "BOOK_CLAIMS": f"{report['delivered']['claims']:,}",
        "BOOK_LOADS": str(len(report["runs"])),
        "REPO": REPO,
    }
    html = shared.fill(TEMPLATE.read_text(encoding="utf-8"), "home")
    for key, value in values.items():
        html = html.replace("{{" + key + "}}", value)
    if "{{" in html:
        raise SystemExit("site: a placeholder in site_template.html has no value")
    return html


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed page is stale")
    args = parser.parse_args(argv)
    html = build()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != html:
            print("stale: docs/index.html. Run: uv run python scripts/build_site.py")
            return 1
        print("site: current")
        return 0
    OUT.write_text(html, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
