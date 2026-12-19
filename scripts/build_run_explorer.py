"""Build docs/explorer/index.html: a self-contained replay of FlowSmith's live runs.

Reads the gitignored trace files in runs/<dir>/<spec>/trace.jsonl and the committed
results in docs/live/. Only metadata is embedded (agent, duration, tokens, cost,
guardrail reason, tool name); no prompts, replies or generated code.

    uv run python scripts/build_run_explorer.py
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "explorer" / "index.html"
TEMPLATE = Path(__file__).with_name("run_explorer_template.html")

LIVE = "docs/live/claude-code-claude-opus-5-5"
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
]
# Run 1 predates the committed results files. Outcomes are from its console log and
# docs/FAILURE_ANALYSIS.md: three specs passed the hidden tests; four stopped at the $1 cap.
RUN1_PASSED = {"staging_ingest", "conformed_dimensions", "credit_and_snapshots"}
RUN_META = {
    "run4": "Commit ce36af8. Every spec passed on Dev's first attempt.",
    "run1": "Commit 816d4b9. Four specs stopped at the $1 cap before Dev's code was tested. "
    "The traces omit the discarded Dev replies, so cost shows about $2.20 under the $7.51 reported.",
    "haiku": "Commit bb7015c. A stricter, cheaper reviewer sent 4 plans back; one spec ran out of plan budget.",
    "grounded": "Commit 1826309. Objections must cite the spec; one blocking round. The one failure was a Dev bug.",
}
SPEC_ORDER = [
    "staging_ingest",
    "conformed_dimensions",
    "facts_and_late_arrivals",
    "credit_and_snapshots",
    "data_quality",
    "operate_and_correct",
    "streaming_serving",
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


def build_run(key: str, label: str, trace_dir: str, seg: int, results: str | None) -> dict:
    graded = {}
    if results:
        for spec in json.loads((ROOT / results).read_text())["specs"]:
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
    return {
        "key": key,
        "label": label,
        "note": RUN_META[key],
        "specs": specs,
        "cost": round(sum(s["cost"] for s in specs), 2),
        "passed": sum(s["passed"] for s in specs),
        "total": len(specs),
    }


def main() -> None:
    runs = [build_run(*r) for r in RUNS]
    for run in runs:
        print(run["key"], f"{run['passed']}/{run['total']}", f"${run['cost']}")
    html = TEMPLATE.read_text().replace("__DATA__", json.dumps(runs, separators=(",", ":")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html)
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
