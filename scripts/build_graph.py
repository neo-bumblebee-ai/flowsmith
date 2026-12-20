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


def _html(graph: dict) -> str:
    cols = {"spec": 0, "module": 1, "test": 2, "run": 3}
    names = {"spec": "Spec", "module": "Module", "test": "Hidden test", "run": "Live result"}
    ypos: dict[str, int] = {}
    counters = {k: 0 for k in cols}
    for kind in cols:
        for n in graph["nodes"]:
            if n["kind"] == kind:
                ypos[n["id"]] = 70 + counters[kind] * 30
                counters[kind] += 1
    height = 90 + max(counters.values()) * 30
    xs = {0: 20, 1: 250, 2: 560, 3: 850}
    kind_of = {n["id"]: n["kind"] for n in graph["nodes"]}
    node_by = {n["id"]: n for n in graph["nodes"]}
    parts = [
        f'<svg viewBox="0 0 1060 {height}" role="img" aria-label="FlowSmith project graph" xmlns="http://www.w3.org/2000/svg">'
    ]
    for kind, col in cols.items():
        parts.append(f'<text x="{xs[col]}" y="30" class="head">{names[kind]}</text>')
    for e in graph["edges"]:
        if e["kind"] in ("depends_on", "imports"):
            continue
        a, b = e["from"], e["to"]
        x1, y1 = xs[cols[kind_of[a]]] + 190, ypos[a]
        x2, y2 = xs[cols[kind_of[b]]], ypos[b]
        mid = (x1 + x2) / 2
        parts.append(f'<path d="M{x1} {y1} C{mid} {y1} {mid} {y2} {x2} {y2}" class="edge {e["kind"]}"/>')
    for n in graph["nodes"]:
        x, y = xs[cols[n["kind"]]], ypos[n["id"]]
        cls = "node " + n["kind"]
        label = n["label"]
        if n["kind"] == "run":
            cls += " ok" if n["passed"] else " bad"
            label = f"{'pass' if n['passed'] else 'fail'}  ${n['cost_usd']:.2f}"
            if n.get("pass_at_k"):
                label += f"  pass@5 {n['pass_at_k']}"
        title = n.get("title") or n["label"]
        parts.append(
            f'<g class="{cls}"><title>{title}</title><rect x="{x}" y="{y - 11}" width="190" height="22" rx="4"/>'
        )
        parts.append(
            f'<text x="{x + 8}" y="{y + 4}">{label.replace("warehouse/", "").replace("tests/", "")}</text></g>'
        )
    parts.append("</svg>")
    n_spec = sum(1 for n in node_by.values() if n["kind"] == "spec")
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>FlowSmith project graph</title><style>"
        ":root{color-scheme:light dark;--bg:#fff;--fg:#1c2530;--mut:#5b6672;--line:#b9c2cc;"
        "--spec:#e6eefb;--mod:#eef6ee;--tst:#fdf3e2;--ok:#d9f0e1;--bad:#fbdcdc}"
        "@media(prefers-color-scheme:dark){:root{--bg:#10151b;--fg:#e6ebf0;--mut:#93a0ad;--line:#3a4552;"
        "--spec:#1c2a42;--mod:#1b2c20;--tst:#3a2d17;--ok:#173523;--bad:#4a1f1f}}"
        "body{margin:0;padding:24px;background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif}"
        "h1{font-size:20px;margin:0 0 4px}p{color:var(--mut);margin:0 0 16px;max-width:70ch}svg{width:100%;height:auto}"
        ".head{font:600 13px system-ui;fill:var(--mut)}.edge{fill:none;stroke:var(--line);stroke-width:1}"
        ".node rect{stroke:var(--line)}.node text{font:12px ui-monospace,monospace;fill:var(--fg)}"
        ".spec rect{fill:var(--spec)}.module rect{fill:var(--mod)}.test rect{fill:var(--tst)}"
        ".run.ok rect{fill:var(--ok);stroke:#3b8f5a}.run.bad rect{fill:var(--bad);stroke:#c24a4a}</style>"
        f"<h1>FlowSmith project graph</h1><p>{n_spec} specs, the modules each builds, the hidden tests that grade it, "
        "and its latest live result. Generated by <code>scripts/build_graph.py</code> from the catalog, "
        "the reference code and the committed results. No model is called.</p>" + "".join(parts) + "</html>\n"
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
