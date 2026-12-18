"""JSONL trace for one spec run."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class Tracer:
    def __init__(self, path: Path, run_id: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.run_id = run_id
        self.steps = 0

    def event(
        self,
        kind: str,
        name: str,
        *,
        ok: bool,
        iteration: int | None = None,
        detail: dict[str, Any] | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        cached_input_tokens: int | None = None,
        cost_usd: float | None = None,
        duration_ms: float | None = None,
        step: bool = False,
    ) -> None:
        if step:
            self.steps += 1
        row = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "step": self.steps if step else None,
            "kind": kind,
            "name": name,
            "iteration": iteration,
            "ok": ok,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cached_input_tokens": cached_input_tokens,
            "cost_usd": cost_usd,
            "duration_ms": duration_ms,
            "detail": detail or {},
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


def load_trace(path: Path) -> list[dict[str, Any]]:
    target = path / "trace.jsonl" if path.is_dir() else path
    if not target.exists():
        raise FileNotFoundError(target)
    rows: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def format_trace(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "empty trace"
    lines = [f"run {rows[0].get('run_id', '')}"]
    for row in rows:
        step = row.get("step")
        prefix = f"{step:>3}" if step else "   "
        extra = ""
        if row.get("tokens_in") is not None:
            extra = f" in={row['tokens_in']} out={row.get('tokens_out')} cost={row.get('cost_usd')}"
            if row.get("cached_input_tokens"):
                extra += f" cached={row['cached_input_tokens']}"
        if row.get("duration_ms") is not None:
            extra += f" {row['duration_ms']:.0f}ms"
        status = "ok" if row.get("ok") else "FAIL"
        lines.append(f"{prefix}  {row['kind']:<10} {row['name']:<18} {status}{extra}")
        detail = row.get("detail") or {}
        persona = detail.get("line")
        if row["kind"] == "role" and persona:
            lines.append(f"       {persona}")
        reason = detail.get("reason")
        if reason and row["kind"] == "guardrail" and not row.get("ok"):
            lines.append(f"       {reason}")
    return "\n".join(lines)
