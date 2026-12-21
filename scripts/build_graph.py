"""Build and check FlowSmith's project graph (no model calls, no cost).

Nodes: spec, module, test, run. Edges: builds (spec -> module), graded_by (spec -> test),
imports (module -> module), depends_on (spec -> spec, derived from module imports),
ran (spec -> latest live result).

    uv run python scripts/build_graph.py              write docs/graph.json and docs/graph/index.html
    uv run python scripts/build_graph.py --check      exit 1 if the wiring is inconsistent
    uv run python scripts/build_graph.py --impact scd2_merge   what a change would touch

The point of the graph is to answer "what does this change touch" and "is every spec fully
wired" before editing, not after a failed run.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

sys.path.insert(0, str(Path(__file__).resolve().parent))

import site_shared as shared  # noqa: E402

from flowsmith.catalog import SCENARIOS  # noqa: E402
from flowsmith.roles import _LAYERS  # noqa: E402

NORTHWIND = ROOT / "examples" / "northwind"
OUT_JSON = ROOT / "docs" / "graph.json"
OUT_HTML = ROOT / "docs" / "graph" / "index.html"
LIVE_FILES = [
    "docs/live/claude-code-claude-opus-5-5.json",
    "docs/live/claude-code-claude-opus-5-5_harder-specs.json",
    "docs/live/claude-code-claude-opus-5-5_daily-load.json",
    "docs/live/claude-code-claude-opus-5-5_stronger-tests.json",
    "docs/live/hard-tier/claude-opus-5-5_r3.json",
]
PASSK_FILE = "docs/live/passk-streaming_serving.json"


def _spec_files() -> dict[str, str]:
    """spec id -> specs/NN_id.md path."""
    out: dict[str, str] = {}
    for path in sorted((ROOT / "specs").glob("*.md")):
        stem = path.stem
        out[stem.split("_", 1)[1] if stem[:2].isdigit() else stem] = path.relative_to(ROOT).as_posix()
    return out


def _imports(path: Path) -> set[str]:
    """Modules under warehouse/ that this file imports."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("warehouse."):
            found.add(node.module.split(".", 1)[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("warehouse."):
                    found.add(alias.name.split(".", 1)[1])
    return found


def _latest_runs() -> dict[str, dict]:
    runs: dict[str, dict] = {}
    for rel in LIVE_FILES:
        path = ROOT / rel
        if not path.is_file():
            continue
        for row in json.loads(path.read_text()).get("specs", []):
            runs[row["id"]] = {
                "passed": bool(row["passed"]),
                "cost_usd": round(float(row.get("cost_usd", 0)), 2),
                "dev_attempts": row.get("dev_attempts"),
                "grade": row.get("grade", ""),
                # Rows recorded before the tests were hidden from Dev have no such field.
                "tests_visible": bool(row.get("tests_visible", True)),
                "source": rel,
            }
    passk = ROOT / PASSK_FILE
    if passk.is_file():
        data = json.loads(passk.read_text())
        runs.setdefault(data["spec"], {})["pass_at_k"] = f"{data['passed']}/{data['k']}"
    return runs


def build() -> dict:
    specs = _spec_files()
    order = list(SCENARIOS)
    runs = _latest_runs()
    nodes: list[dict] = []
    edges: list[dict] = []
    owner: dict[str, str] = {}  # module name -> spec id

    for sid in order:
        sc = SCENARIOS[sid]
        nodes.append(
            {
                "id": f"spec:{sid}",
                "kind": "spec",
                "label": sid,
                "title": sc.title,
                "order": order.index(sid) + 1,
                "layers": _LAYERS.get(sid, []),
                "file": specs.get(sid),
            }
        )
        for rel in sc.files:
            if rel.endswith(".py"):
                owner[Path(rel).stem] = sid

    seen_nodes: set[str] = set()
    for sid in order:
        sc = SCENARIOS[sid]
        for rel in sc.files:
            nid = f"module:{rel}"
            if nid not in seen_nodes:
                seen_nodes.add(nid)
                nodes.append({"id": nid, "kind": "module", "label": rel, "spec": sid})
            edges.append({"from": f"spec:{sid}", "to": nid, "kind": "builds"})
        for rel in sc.tests:
            nid = f"test:{rel}"
            if nid not in seen_nodes:
                seen_nodes.add(nid)
                nodes.append({"id": nid, "kind": "test", "label": rel, "spec": sid})
            edges.append({"from": f"spec:{sid}", "to": nid, "kind": "graded_by"})
        if sid in runs and "passed" in runs[sid]:
            nodes.append({"id": f"run:{sid}", "kind": "run", "label": f"live {sid}", **runs[sid]})
            edges.append({"from": f"spec:{sid}", "to": f"run:{sid}", "kind": "ran"})

    deps: set[tuple[str, str]] = set()
    for sid in order:
        for rel in SCENARIOS[sid].files:
            path = NORTHWIND / rel
            if not rel.endswith(".py") or not path.is_file():
                continue
            for dep in sorted(_imports(path)):
                if dep not in owner:
                    continue
                edges.append({"from": f"module:{rel}", "to": f"module:warehouse/{dep}.py", "kind": "imports"})
                if owner[dep] != sid:
                    deps.add((sid, owner[dep]))
    for a, b in sorted(deps):
        edges.append({"from": f"spec:{a}", "to": f"spec:{b}", "kind": "depends_on"})

    return {"nodes": nodes, "edges": edges}


def check(graph: dict) -> list[str]:
    problems: list[str] = []
    specs = _spec_files()
    for sid in specs:
        if sid not in SCENARIOS:
            problems.append(f"spec file for {sid} has no Scenario in catalog.py")
        if sid not in _LAYERS:
            problems.append(f"{sid} has no entry in roles._LAYERS")
    for sid, sc in SCENARIOS.items():
        if sid not in specs:
            problems.append(f"Scenario {sid} has no specs/NN_{sid}.md")
        for rel in (*sc.files, *sc.tests):
            if not (NORTHWIND / rel).is_file():
                problems.append(f"{sid}: {rel} is missing under examples/northwind")
    claimed = {Path(r).name for sc in SCENARIOS.values() for r in sc.tests}
    for path in sorted((NORTHWIND / "tests").glob("test_*.py")):
        if path.name not in claimed:
            problems.append(f"hidden test {path.name} belongs to no Scenario")
    owned = {r for sc in SCENARIOS.values() for r in sc.files}
    for path in sorted((NORTHWIND / "warehouse").glob("*.py")):
        rel = f"warehouse/{path.name}"
        if path.name != "__init__.py" and rel not in owned:
            problems.append(f"module {rel} belongs to no Scenario")
    ids = [n["id"] for n in graph["nodes"] if n["kind"] == "spec"]
    later = {n["id"]: n["order"] for n in graph["nodes"] if n["kind"] == "spec"}
    for e in graph["edges"]:
        if e["kind"] == "depends_on" and later[e["to"]] > later[e["from"]]:
            problems.append(f"{e['from']} depends on a later spec {e['to']}")
    if not ids:
        problems.append("graph has no specs")
    return problems


def impact(graph: dict, target: str) -> list[str]:
    """Everything that would be touched by changing a spec or module (reverse closure)."""
    key = target if ":" in target else f"spec:{target}"
    if not any(n["id"] == key for n in graph["nodes"]):
        key = f"module:{target}"
    reverse: dict[str, set[str]] = {}
    for e in graph["edges"]:
        if e["kind"] in ("imports", "depends_on"):
            reverse.setdefault(e["to"], set()).add(e["from"])
    hit, todo = {key}, [key]
    while todo:
        for src in reverse.get(todo.pop(), ()):
            if src not in hit:
                hit.add(src)
                todo.append(src)
    by_id = {n["id"]: n for n in graph["nodes"]}
    specs = {n for n in hit if n.startswith("spec:")}
    specs |= {f"spec:{by_id[n]['spec']}" for n in hit if n.startswith("module:")}
    touched = hit | specs
    for e in graph["edges"]:
        if e["from"] in specs and e["kind"] in ("builds", "graded_by", "ran"):
            touched.add(e["to"])
    return sorted(touched)


def _diagram(graph: dict) -> str:
    """The four-column wiring diagram as one SVG. It is wide, so the page lets it scroll sideways."""
    cols = {"spec": 0, "module": 1, "test": 2, "run": 3}
    names = {
        "spec": "Spec",
        "module": "Module it builds",
        "test": "Test file that grades it",
        "run": "Latest live result",
    }
    ypos: dict[str, int] = {}
    counters = {k: 0 for k in cols}
    for kind in cols:
        for n in graph["nodes"]:
            if n["kind"] == kind:
                ypos[n["id"]] = 58 + counters[kind] * 30
                counters[kind] += 1
    height = 70 + max(counters.values()) * 30
    xs = {0: 4, 1: 250, 2: 520, 3: 820}
    width = {0: 190, 1: 200, 2: 230, 3: 176}
    kind_of = {n["id"]: n["kind"] for n in graph["nodes"]}
    parts = [f'<svg viewBox="0 0 1000 {height}" width="1000" height="{height}" role="img" aria-label="Project wiring">']
    for kind, col in cols.items():
        parts.append(f'<text x="{xs[col]}" y="24" class="head">{names[kind]}</text>')
    for e in graph["edges"]:
        if e["kind"] in ("depends_on", "imports"):
            continue
        a, b = e["from"], e["to"]
        x1, y1 = xs[cols[kind_of[a]]] + width[cols[kind_of[a]]], ypos[a]
        x2, y2 = xs[cols[kind_of[b]]], ypos[b]
        mid = (x1 + x2) / 2
        parts.append(f'<path d="M{x1} {y1} C{mid} {y1} {mid} {y2} {x2} {y2}" class="edge"/>')
    for n in graph["nodes"]:
        col = cols[n["kind"]]
        x, y = xs[col], ypos[n["id"]]
        cls = "node " + n["kind"]
        label = n["label"].replace("warehouse/", "").replace("tests/", "")
        if n["kind"] == "run":
            cls += " ok" if n["passed"] else " bad"
            label = f"{'pass' if n['passed'] else 'fail'}  ${n['cost_usd']:.2f}"
            if n.get("pass_at_k"):
                label += f"  {n['pass_at_k']} runs"
        parts.append(f'<g class="{cls}"><rect x="{x}" y="{y - 11}" width="{width[col]}" height="22" rx="4"/>')
        parts.append(f'<text x="{x + 8}" y="{y + 4}">{label}</text></g>')
    parts.append("</svg>")
    return "".join(parts)


def _html(graph: dict) -> str:
    nodes = {n["id"]: n for n in graph["nodes"]}
    out: dict[tuple[str, str], list[str]] = {}
    for e in graph["edges"]:
        out.setdefault((e["from"], e["kind"]), []).append(e["to"])
    short = lambda node_id: node_id.split(":", 1)[1].replace("warehouse/", "").replace("tests/", "")  # noqa: E731
    tags = lambda ids: "".join(f"<code>{short(i)}</code>" for i in ids) or '<span class="none">none</span>'  # noqa: E731
    cards = []
    for spec in sorted((n for n in graph["nodes"] if n["kind"] == "spec"), key=lambda n: n["order"]):
        run = nodes.get(f"run:{spec['label']}")
        result = '<span class="chip flat">No live run yet</span>'
        if run:
            verdict = "Passed" if run["passed"] else "Failed"
            if run["passed"] and run["dev_attempts"] > 1:
                verdict = f"Passed on attempt {run['dev_attempts']}"
            mode = "tests hidden" if not run.get("tests_visible", True) else "tests visible to the coder"
            kind = "good" if run["passed"] else "crit"
            result = (
                f'<span class="chip {kind}">{"✓" if run["passed"] else "✕"} {verdict}</span>'
                f'<span class="meta">${run["cost_usd"]:.2f} · {run["grade"]} · {mode}</span>'
            )
        cards.append(
            f'<article class="card g"><p class="num">{spec["order"]:02d}</p><h3><code>{spec["label"]}</code></h3>'
            f'<p class="note">{spec["title"]}.</p><dl>'
            f"<div><dt>Builds</dt><dd>{tags(out.get((spec['id'], 'builds'), []))}</dd></div>"
            f"<div><dt>Graded by</dt><dd>{tags(out.get((spec['id'], 'graded_by'), []))}</dd></div>"
            f"<div><dt>Needs</dt><dd>{tags(out.get((spec['id'], 'depends_on'), []))}</dd></div>"
            f'<div><dt>Latest run</dt><dd class="res">{result}</dd></div></dl></article>'
        )
    count = lambda kind: sum(1 for n in graph["nodes"] if n["kind"] == kind)  # noqa: E731
    needs = sum(1 for e in graph["edges"] if e["kind"] == "depends_on")
    hidden = sum(1 for n in graph["nodes"] if n["kind"] == "run" and not n.get("tests_visible", True))
    tiles = "".join(
        f'<div class="tile"><div class="k">{label}</div><div class="v">{value}</div><div class="d">{detail}</div></div>'
        for label, value, detail in (
            ("Specs", count("spec"), "built in order, on one warehouse"),
            ("Modules", count("module"), "of reference code"),
            ("Test files", count("test"), "the coder never sees them"),
            ("Links between specs", needs, "a spec that imports another's module"),
        )
    )
    style = (
        ".cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:16px}"
        ".g{position:relative}.g .num{position:absolute;right:16px;top:14px;margin:0;font:600 12px var(--mono);"
        "color:var(--ink-3)}"
        ".g h3 code{font-size:15px;font-weight:650}.g .note{font-size:13.5px;color:var(--ink-2);margin:2px 0 12px}"
        ".g dl{margin:0}.g dl div{display:grid;grid-template-columns:78px 1fr;gap:10px;padding:8px 0;"
        "border-top:1px solid var(--rule-2);font-size:13px}.g dt{color:var(--ink-3);font:600 11px/1.9 var(--mono);"
        "letter-spacing:.05em;text-transform:uppercase}"
        ".g dd{margin:0;display:flex;flex-wrap:wrap;gap:5px;align-items:center}"
        ".g dd code{background:var(--rule-2);border-radius:4px;padding:2px 6px;font-size:12px}"
        ".none{color:var(--ink-3)}.meta{color:var(--ink-2);font-size:12.5px;flex-basis:100%}"
        ".wire{min-width:1000px}"
        ".head{font:600 11px var(--mono);letter-spacing:.06em;text-transform:uppercase;fill:var(--ink-3)}"
        ".edge{fill:none;stroke:var(--rule);stroke-width:1}.node rect{fill:var(--surface);stroke:var(--rule)}"
        ".node text{font:12px var(--mono);fill:var(--ink)}.spec rect{fill:var(--s1-soft);stroke:var(--s1-soft)}"
        ".run.ok rect{fill:var(--good-bg);stroke:var(--good)}.run.bad rect{fill:var(--crit-bg);stroke:var(--crit)}"
    )
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>FlowSmith project graph</title>\n<style>\n{shared.css()}\n{style}\n</style>\n</head>\n<body>\n"
        f"{shared.masthead('graph')}\n<main>\n"
        '<p class="eyebrow">Project graph</p>\n<h1>What each spec builds, and what grades it</h1>\n'
        '<p class="lede">The specs build on each other. This map is generated from the spec catalog, the imports in '
        "the reference code and the committed results, so it cannot drift from the code.</p>\n"
        f'<p class="sub">A check fails the build if a spec has no tests, a module belongs to no spec, or a spec '
        f"depends on a later one. {hidden} of the latest runs were graded with the tests hidden. The older ones are "
        "labelled.</p>\n"
        f'<div class="tiles">{tiles}</div>\n'
        '<section class="sec"><p class="eyebrow">Spec by spec</p><h2>Fifteen steps to one warehouse</h2>'
        '<p class="sub">Each card lists the modules a spec builds, the test files that grade it, the earlier specs it '
        "needs, and its latest graded run on Opus 5.5.</p>"
        f'<div class="cards">{"".join(cards)}</div></section>\n'
        '<section class="sec"><p class="eyebrow">Wiring</p><h2>The same map as one diagram</h2>'
        '<p class="sub">Scroll sideways on a small screen.</p>'
        f'<div class="card"><div class="scroll"><div class="wire">{_diagram(graph)}</div></div></div></section>\n'
        f'<p class="foot">Generated by <code>scripts/build_graph.py</code>. No model is called. '
        f'<a href="{shared.REPO}">FlowSmith on GitHub</a></p>\n</main>\n</body>\n</html>\n'
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 on wiring problems; write nothing")
    ap.add_argument("--impact", metavar="SPEC_OR_MODULE", help="list what a change would touch")
    args = ap.parse_args()
    graph = build()
    if args.check:
        problems = check(graph)
        stale = OUT_JSON.is_file() and json.loads(OUT_JSON.read_text()) != graph
        if stale:
            problems.append("docs/graph.json is stale: run scripts/build_graph.py")
        for p in problems:
            print("graph:", p)
        n = sum(1 for x in graph["nodes"] if x["kind"] == "spec")
        print(f"graph: {n} specs, {len(graph['nodes'])} nodes, {len(graph['edges'])} edges, {len(problems)} problems")
        return 1 if problems else 0
    if args.impact:
        for item in impact(graph, args.impact):
            print(item)
        return 0
    OUT_JSON.write_text(json.dumps(graph, indent=2) + "\n")
    OUT_HTML.parent.mkdir(parents=True, exist_ok=True)
    OUT_HTML.write_text(_html(graph))
    print(f"wrote {OUT_JSON.relative_to(ROOT)} and {OUT_HTML.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
