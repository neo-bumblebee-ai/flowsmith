"""Build docs/explorer/index.html: a self-contained replay of FlowSmith's live runs.

Reads the gitignored trace files in runs/<dir>/<spec>/trace.jsonl and the committed
results in docs/live/. Only metadata is embedded (agent, duration, tokens, cost,
guardrail reason, tool name); no prompts, replies or generated code.

    uv run python scripts/build_run_explorer.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import site_shared as shared  # noqa: E402

OUT = ROOT / "docs" / "explorer" / "index.html"
TEMPLATE = Path(__file__).with_name("run_explorer_template.html")

LIVE = "docs/live/claude-code-claude-opus-5-5"
PASSK = "docs/live/passk-streaming_serving.json"
# (key, label, trace dir, which segment of each trace file, results file or None)
RUNS = [
    ("run4", "Baseline: 7/7", "eval", -1, f"{LIVE}.json"),
    ("run1", "First live run: 3/7", "eval", 0, None),
    ("haiku", "Haiku plan reviewers: 6/7", "eval-haiku", -1, f"{LIVE}_plan-review-claude-haiku-5-5.json"),
    (
        "grounded",
        "Haiku, grounded objections: 6/7",
        "eval-grounded",
        -1,
        f"{LIVE}_plan-review-claude-haiku-5-5_grounded.json",
    ),
    ("harder", "Harder specs: 3/3", "eval-harder", -1, f"{LIVE}_harder-specs.json"),
    *[
        (f"passk{i}", f"pass@5 #{i}: {'fail' if i == 1 else 'pass'}", f"passk-{i}", -1, (PASSK, i - 1))
        for i in range(1, 6)
    ],
]
# The three-model comparison, graded with the tests hidden from Dev: (short name, label, model id).
HARD = "docs/live/hard-tier"
MODELS = (
    ("opus", "Opus 5.5", "claude-opus-5-5"),
    ("sonnet", "Sonnet 5.5", "claude-sonnet-5-5"),
    ("haiku", "Haiku 5.5", "claude-haiku-5-5"),
)
HIDDEN_RUNS = [
    (f"hidden-{short}-{n}", f"{label}, round {n}", f"cmp-{short}-r{n}", -1, f"{HARD}/{model}_r{n}.json")
    for short, label, model in MODELS
    for n in (1, 2, 3)
]
GROUP_HIDDEN = "Tests hidden from the coder (December 2026)"
GROUP_VISIBLE = "Earlier runs, tests visible to the coder"
# Run 1 predates the committed results files. Outcomes are from its console log and
# docs/FAILURE_ANALYSIS.md: three specs passed the hidden tests; four stopped at the $1 cap.
RUN1_PASSED = {"staging_ingest", "conformed_dimensions", "credit_and_snapshots"}
RUN_META = {
    "run4": "Commit ce36af8. Every spec passed on Dev's first attempt.",
    "run1": "Commit 816d4b9. Four specs stopped at the $1 cap before Dev's code was tested. "
    "The traces omit the discarded Dev replies, so cost shows about $2.20 under the $7.51 reported.",
    "haiku": "Commit bb7015c. A stricter, cheaper reviewer sent 4 plans back; one spec ran out of plan budget.",
    "grounded": "Commit 1826309. Objections must cite the spec; one blocking round. The one failure was a Dev bug.",
    "harder": "Three later specs (SCD2 merge, schema drift, CDC dedupe), run together. All passed first try.",
    **{
        f"passk{i}": "One of five independent runs of streaming_serving with the same model and settings. "
        + (
            "Dev failed the interface check, then the approval-rate test, and hit the three-attempt cap."
            if i == 1
            else "Dev passed on its first attempt and the hidden test graded it."
        )
        for i in range(1, 6)
    },
}
SPEC_ORDER = [
    "staging_ingest",
    "conformed_dimensions",
    "facts_and_late_arrivals",
    "credit_and_snapshots",
    "data_quality",
    "operate_and_correct",
    "streaming_serving",
    "scd2_merge",
    "schema_drift",
    "cdc_dedupe",
    "earned_premium",
    "scd2_backdated",
    "loss_triangle",
]


def _ts(value: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(value).timestamp()


def _segments(records: list[dict]) -> list[list[dict]]:
    """A trace file is appended to across runs; a new run starts at Riya's first call."""
    segs: list[list[dict]] = []
    for rec in records:
        if rec["kind"] == "llm" and rec["name"] == "riya" and rec["step"] == 1:
            segs.append([])
        if segs:
            segs[-1].append(rec)
    # `flowsmith eval` with the mock provider appends to the same files; drop those runs.
    return [seg for seg in segs if (seg[0].get("detail") or {}).get("provider") != "mock"]


def _event(rec: dict, t0: float) -> dict:
    end = _ts(rec["ts"]) - t0
    dur = (rec["duration_ms"] or 0) / 1000
    detail = rec.get("detail") or {}
    label = ""
    if rec["kind"] == "guardrail":
        label = detail.get("reason", "")
    elif rec["kind"] == "stop":
        label = detail.get("reason", "")
    elif rec["kind"] == "plan_signoff":
        label = detail.get("line", "")
    elif rec["kind"] == "role":
        label = detail.get("action", "")
    elif rec["kind"] == "tool":
        label = str(detail.get("preview", ""))[:140]
    elif rec["kind"] == "note":
        label = detail.get("reason", "")
    return {
        "k": rec["kind"],
        "n": rec["name"],
        "s": round(max(0.0, end - dur), 2),
        "e": round(max(0.0, end), 2),
        "ok": bool(rec["ok"]),
        "c": round(rec["cost_usd"] or 0, 4) if rec["kind"] == "llm" else 0,
        "ti": rec["tokens_in"] or 0,
        "to": rec["tokens_out"] or 0,
        "l": label[:160],
    }


def build_run(key: str, label: str, trace_dir: str, seg: int, results: str | tuple[str, int] | None) -> dict:
    graded = {}
    if results:
        path, index = (results, None) if isinstance(results, str) else results
        data = json.loads((ROOT / path).read_text())
        if index is not None:
            data = data["runs"][index]["result"]
        for spec in data["specs"]:
            graded[spec["id"]] = spec
    specs = []
    for spec_id in SPEC_ORDER:
        path = ROOT / "runs" / trace_dir / spec_id / "trace.jsonl"
        if not path.exists():
            continue
        records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        segs = _segments(records)
        if not segs:
            continue
        rows = segs[seg]
        first = rows[0]
        t0 = _ts(first["ts"]) - (first["duration_ms"] or 0) / 1000
        events = [_event(r, t0) for r in rows]
        stops = [e for e in events if e["k"] == "stop"]
        info = graded.get(spec_id)
        if info:
            passed = bool(info["passed"])
            stop_reason = info["stop_reason"]
            grade = info.get("grade", "")
        else:
            passed = spec_id in RUN1_PASSED
            stop_reason = stops[-1]["l"] if stops and not stops[-1]["ok"] else "approved"
            grade = ""
        specs.append(
            {
                "id": spec_id,
                "passed": passed,
                "stop": stop_reason,
                "grade": grade,
                "cost": round(sum(e["c"] for e in events if e["k"] == "llm"), 4),
                "wall": round(max(e["e"] for e in events), 1),
                "events": events,
            }
        )
    note = RUN_META.get(key)
    if note is None:
        parts = [
            f"{s['id']} "
            + (
                "passed first try"
                if graded[s["id"]]["passed"] and graded[s["id"]]["dev_attempts"] == 1
                else f"passed on attempt {graded[s['id']]['dev_attempts']}"
                if graded[s["id"]]["passed"]
                else f"failed after {graded[s['id']]['dev_attempts']} attempts"
            )
            for s in specs
        ]
        note = "All six agents on this model, tests hidden from the coder. " + "; ".join(parts) + "."
        label = f"{label}: {sum(s['passed'] for s in specs)}/{len(specs)}"
    return {
        "key": key,
        "label": label,
        "group": GROUP_VISIBLE if key in RUN_META else GROUP_HIDDEN,
        "note": note,
        "specs": specs,
        "cost": round(sum(s["cost"] for s in specs), 2),
        "passed": sum(s["passed"] for s in specs),
        "total": len(specs),
    }


AGENT_COLORS = {
    "riya": "#257de0",
    "ava": "#f47230",
    "dev": "#00b894",
    "tess": "#f2a600",
    "dex": "#ee7fac",
    "leo": "#008a17",
}
LANES = ["riya", "ava", "dev", "tess", "dex", "leo", "tools", "guardrails"]


def preview_svg(run: dict, spec_id: str) -> str:
    """A static timeline of one spec for the README, drawn without a browser."""
    spec = next(s for s in run["specs"] if s["id"] == spec_id)
    width, left, row, top = 880, 96, 26, 74
    height = top + len(LANES) * row + 54
    span = max(1.0, max(e["e"] for e in spec["events"]))

    def x(t: float) -> float:
        return left + t / span * (width - left - 24)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Timeline of {spec_id}: agent calls, tool calls and guardrail checks">',
        f'<rect width="{width}" height="{height}" rx="12" fill="#ffffff" stroke="#e4e4e0"/>',
        '<g font-family="-apple-system,Segoe UI,Roboto,sans-serif" fill="#666666" font-size="12">',
        f'<text x="24" y="34" font-size="16" font-weight="600" fill="#191919">FlowSmith Run Explorer: '
        f"{spec_id.replace('_', ' ')}</text>",
        f'<text x="24" y="54">{"passed" if spec["passed"] else "stopped"} · ${spec["cost"]:.2f} · '
        f"{int(spec['wall'])}s · every agent call, tool call and guardrail check</text>",
    ]
    for i in range(6):
        gx = x(span * i / 5)
        out.append(
            f'<line x1="{gx:.1f}" x2="{gx:.1f}" y1="{top}" y2="{top + len(LANES) * row}" stroke="#eeeeea"/>'
            f'<text x="{gx:.1f}" y="{top + len(LANES) * row + 18}" text-anchor="middle">{int(span * i / 5)}s</text>'
        )
    for i, lane in enumerate(LANES):
        y = top + i * row
        out.append(f'<text x="{left - 10}" y="{y + row / 2 + 4}" text-anchor="end">{lane.capitalize()}</text>')
        out.append(f'<line x1="{left}" x2="{width - 24}" y1="{y + row}" y2="{y + row}" stroke="#eeeeea"/>')
    for e in spec["events"]:
        if e["k"] == "llm" and e["n"] in AGENT_COLORS:
            y = top + LANES.index(e["n"]) * row + 5
            w = max(3.0, x(e["e"]) - x(e["s"]))
            out.append(
                f'<rect x="{x(e["s"]):.1f}" y="{y}" width="{w:.1f}" height="{row - 10}" rx="3" '
                f'fill="{AGENT_COLORS[e["n"]]}" stroke="#ffffff" stroke-width="2"/>'
            )
        elif e["k"] in ("tool", "guardrail"):
            lane = "tools" if e["k"] == "tool" else "guardrails"
            y = top + LANES.index(lane) * row + 9
            out.append(f'<rect x="{x(e["s"]) - 1:.1f}" y="{y}" width="2.5" height="{row - 18}" rx="1" fill="#8a8a85"/>')
    out.append("</g></svg>")
    return "\n".join(out)


def main() -> None:
    runs = [build_run(*r) for r in (*HIDDEN_RUNS, *RUNS)]
    for run in runs:
        print(run["key"], f"{run['passed']}/{run['total']}", f"${run['cost']}")
    html = shared.fill(TEMPLATE.read_text(encoding="utf-8"), "explorer")
    html = html.replace("__DATA__", json.dumps(runs, separators=(",", ":")).replace("</", "<\\/"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html)
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")
    img = ROOT / "docs" / "img" / "explorer-preview.svg"
    baseline = next(run for run in runs if run["key"] == "run4")
    img.write_text(preview_svg(baseline, "streaming_serving"))
    print(f"wrote {img.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
