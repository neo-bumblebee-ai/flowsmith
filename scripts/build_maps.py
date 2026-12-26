"""Build the maps a visitor finds their way with: docs/CODE_MAP.md and docs/live/README.md.

    uv run python scripts/build_maps.py

The code map takes each file's first docstring line and the project graph's spec, module and test
links. The record list takes its numbers from the result files. tests/test_maps.py fails when either
page is out of date, when a new file has no description, or when any link in the docs is broken.
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CODE_MAP = ROOT / "docs" / "CODE_MAP.md"
RECORDS = ROOT / "docs" / "live" / "README.md"
BUILT_BY = "<!-- Built by scripts/build_maps.py. Do not edit by hand. -->"

SECTIONS = (
    ("The harness", "src/flowsmith/", "The agents, the loop that runs them, and the limits on what they may do."),
    ("The reference warehouse", "examples/northwind/", "The solution the specs are graded against."),
    ("Dashboards and Docker", "deploy/", "Superset, the public gateway and the streaming demo."),
    ("Scripts", "scripts/", "Build the published pages and measure the tests. None of them calls a model."),
    ("Tests of the harness", "tests/", "Run with `uv run pytest`. No model calls; Docker only in `make containers`."),
    ("Agent skills", "skills/", "What each role is told, and the short playbooks Dev and Tess load."),
    ("Project skills", ".claude/skills/", "Repeatable jobs on this repo for Claude Code."),
)
# Files that cannot describe themselves.
DESCRIPTIONS = {
    "src/flowsmith/pricing.toml": "Model prices. The only place they live.",
    "src/flowsmith/skills/playbooks/dev_build.md": "The build playbook Dev follows.",
    "examples/northwind/README.md": "What the reference warehouse is and how to run it.",
    "examples/northwind/dq/rules.yaml": "The data-quality rules, as data.",
    "examples/northwind/tests/fuzz_expected.json": "Hashes the random-feed tests compare with.",
    "deploy/Dockerfile": "The image for the stream's producer and consumer.",
    "deploy/docker-compose.yml": "Every container, bound to this machine only.",
    "deploy/gateway/default.conf.template": "The list of paths a visitor from the internet may open.",
    "deploy/superset/Dockerfile": "Superset with a Postgres driver and the web files that add click to filter.",
    "deploy/superset/credit_risk_live.yaml": "The live credit dashboard, as code.",
    "deploy/superset/northwind.svg": "The logo.",
    "deploy/superset/warehouse.yaml": "The Northwind Warehouse dashboard, as code: metrics, filters, charts, layout.",
    "scripts/report_template.html": "Template of the warehouse report.",
    "scripts/run_explorer_template.html": "Template of the run explorer.",
    "scripts/site_template.html": "Template of the front page.",
    "scripts/site.css": "The stylesheet every published page shares.",
    "skills/lessons.md": "Notes kept from failed iterations.",
}
RECORD_NOTES = {
    "hard-tier": "Hard tier, three rounds per model",
    "hidden-first12": "First twelve specs",
    "hidden-all": "All fifteen specs",
    "hidden-facts-rerun": "`facts_and_late_arrivals` again, after its spec was fixed",
    "hidden-streaming-rerun": "`streaming_serving` again, after Dev was given the whole spec",
    "": "The seven original specs",
    "harder-specs": "Three harder specs",
    "daily-load": "`daily_load` alone",
    "stronger-tests": "Twelve specs, against strengthened tests",
    "plan-review-claude-haiku-5-5": "Ablation: Haiku 5.5 reviews the plans",
    "plan-review-claude-haiku-5-5_grounded": "Ablation: Haiku 5.5 reviews, objections must cite the spec",
    "plan-review-ollama-qwen2.5-coder-14b": "Ablation: a local model reviews the plans",
}


def tracked(prefix: str) -> list[str]:
    """Files git knows, plus new ones not ignored, so the map is right before the commit too."""
    command = ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", prefix]
    listed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return sorted(path for path in set(listed.splitlines()) if (ROOT / path).is_file())


def describe(path: str, graded: dict[str, list[str]]) -> str:
    """One line on what a file is for. Raises when there is nothing to say about it."""
    if path in DESCRIPTIONS:
        return DESCRIPTIONS[path]
    text = (ROOT / path).read_text(encoding="utf-8")
    line = ""
    if path.endswith(".py"):
        line = (ast.get_docstring(ast.parse(text)) or "").split("\n")[0].replace("``", "`")
    elif path.endswith("SKILL.md"):
        line = next((row[12:].strip().strip("\"'") for row in text.splitlines() if row.startswith("description:")), "")
        line = line.split(". ")[0].rstrip(".") + "."
    elif path.endswith(".md"):
        line = next((row.lstrip("# ") for row in text.splitlines() if row.startswith("# ")), "")
    if not line and path in graded:
        line = "Hidden tests of " + ", ".join(f"`{spec}`" for spec in graded[path]) + "."
    if not line:
        raise ValueError(f"{path}: give it a docstring, or a line in DESCRIPTIONS in scripts/build_maps.py")
    return line.replace("|", "\\|")


def code_map() -> str:
    graph = json.loads((ROOT / "docs" / "graph.json").read_text(encoding="utf-8"))
    base = "examples/northwind/"
    builds: dict[str, list[str]] = {}
    grades: dict[str, list[str]] = {}
    graded: dict[str, list[str]] = {}
    for edge in graph["edges"]:
        if edge["kind"] not in ("builds", "graded_by"):
            continue
        spec, path = edge["from"].partition(":")[2], base + edge["to"].partition(":")[2]
        (builds if edge["kind"] == "builds" else grades).setdefault(spec, []).append(path)
        if edge["kind"] == "graded_by":
            graded.setdefault(path, []).append(spec)

    def links(paths: list[str]) -> str:
        shown = [path for path in paths if not path.endswith(("conftest.py", "fuzz_support.py"))]
        return ", ".join(f"[`{Path(path).name}`](../{path})" for path in shown) or "none"

    specs = sorted((node for node in graph["nodes"] if node["kind"] == "spec"), key=lambda node: node["order"])
    lines = [
        BUILT_BY,
        "# Code map",
        "",
        "Every source file, with one line on what it is for. "
        "The [README](../README.md) explains the project; [docs](README.md) lists the reports and results.",
        "",
        "**New here?** Read a spec, then the module it asks for, then the tests that grade it. "
        "To follow a run through the harness, start at "
        "[`cli.py`](../src/flowsmith/cli.py), then [`evals.py`](../src/flowsmith/evals.py) and "
        "[`team.py`](../src/flowsmith/team.py).",
        "",
        "- [The specs](#the-specs)",
        *(f"- [{title}](#{title.lower().replace(' ', '-')}): `{prefix}`" for title, prefix, _ in SECTIONS),
        "- [Settings](#settings)",
        "",
        "## The specs",
        "",
        "Each spec is the brief the agents get. They run in this order, and each builds on the ones before it.",
        "",
        "| # | Spec | What it asks for | Reference code | Hidden tests |",
        "| ---: | --- | --- | --- | --- |",
        *(
            f"| {spec['order']} | [`{spec['label']}`](../{spec['file']}) | {spec['title']} "
            f"| {links(builds.get(spec['label'], []))} | {links(grades.get(spec['label'], []))} |"
            for spec in specs
        ),
    ]
    for title, prefix, about in SECTIONS:
        files = [path for path in tracked(prefix) if not path.endswith(("py.typed", ".gitignore"))]
        rows = [path for path in files if not path.startswith(f"{base}data/")]
        lines += ["", f"## {title}", "", about, "", "| File | What it is |", "| --- | --- |"]
        lines += [f"| [`{path.removeprefix(prefix)}`](../{path}) | {describe(path, graded)} |" for path in rows]
        if len(rows) < len(files):
            count = len(files) - len(rows)
            lines.append(
                f"| [`data/`](../{base}data) | {count} small synthetic feeds, each row there to test one rule. |"
            )
    lines += [
        "",
        "## Settings",
        "",
        "| File | What it is |",
        "| --- | --- |",
        "| [`flowsmith.toml`](../flowsmith.toml) | Models, budgets and autopilot limits. |",
        "| [`flowsmith.ollama.toml`](../flowsmith.ollama.toml) | The same, with local models. |",
        "| [`guardrails.yaml`](../guardrails.yaml) | What the agents may write and run. |",
        "| [`.env.example`](../.env.example) | The environment variables, with placeholders. |",
        "| [`Makefile`](../Makefile) | Short commands for everything above. |",
        "| [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) | What runs on every push. |",
    ]
    return "\n".join(lines) + "\n"


def _row(path: Path, note: str) -> str:
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    specs = record["specs"]
    first = sum(1 for spec in specs if spec["passed"] and spec["iterations"] == 1)
    link = path.relative_to(RECORDS.parent).as_posix()
    cost = record["total_cost_usd"]
    return f"| {note} | `{record['model']}` | {record['pass_rate']} | {first} | ${cost:,.2f} | [record]({link}) |"


def records() -> str:
    head = ["| Run | Model | Passed | First try | Cost | File |", "| --- | --- | ---: | ---: | ---: | --- |"]
    hidden: list[str] = []
    visible: list[str] = []
    for path in sorted(RECORDS.parent.glob("*.json")):
        if path.name.startswith("passk-"):
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        kind = path.stem.removeprefix(f"{record['provider']}-{record['model']}").lstrip("_")
        blind = all(spec.get("tests_visible") is False for spec in record["specs"])
        if kind not in RECORD_NOTES:
            raise ValueError(f"{path.name}: say what this run was, in RECORD_NOTES in scripts/build_maps.py")
        (hidden if blind else visible).append(_row(path, RECORD_NOTES[kind]))
    for path in sorted((RECORDS.parent / "hard-tier").glob("*.json")):
        hidden.append(_row(path, f"{RECORD_NOTES['hard-tier']}: round {path.stem[-1]}"))
    repeat = json.loads((RECORDS.parent / "passk-streaming_serving.json").read_text(encoding="utf-8"))
    return (
        "\n".join(
            [
                BUILT_BY,
                "# Live run records",
                "",
                "One file per live run, as the harness wrote it: per spec the result, attempts, tokens, cost, "
                "time and the role it stopped at. Costs are at list price. "
                "The [README](../../README.md#live-results-with-hidden-tests) says what the numbers mean, and the "
                "[run explorer](https://neo-bumblebee-ai.github.io/flowsmith/explorer/) replays many of the runs.",
                "",
                "## Tests hidden from the coder",
                "",
                "These are the results to quote.",
                "",
                *head,
                *hidden,
                "",
                "## Tests visible to the coder",
                "",
                "Recorded before I found that the coder's prompt contained the tests "
                "([what happened](../../README.md#the-tests-were-not-hidden)). "
                "The costs and harness lessons hold; the pass rates say less.",
                "",
                *head,
                *visible,
                "",
                f"The same spec run {repeat['k']} times, {repeat['passed']} passed: "
                "[`passk-streaming_serving.json`](passk-streaming_serving.json).",
            ]
        )
        + "\n"
    )


def main() -> int:
    for path, text in ((CODE_MAP, code_map()), (RECORDS, records())):
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
