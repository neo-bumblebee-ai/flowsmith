"""Append-only notes captured after a failed iteration.

This is not a learning algorithm. The next prompt includes the latest notes.
A person promotes a repeated note into a SKILL.md pack.
"""

from __future__ import annotations

from pathlib import Path


class Lessons:
    def __init__(self, path: Path, seed: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(seed.rstrip() + "\n", encoding="utf-8")
        self.path = path

    def latest(self, limit: int = 2500) -> str:
        text = self.path.read_text(encoding="utf-8")
        return text[-limit:]

    def append_failure(self, spec_id: str, iteration: int, detail: str) -> None:
        block = (
            f"\n## {spec_id} iteration {iteration}\n"
            f"- {detail.strip()}\n"
            "- lesson: read the failing assertion before changing the next file.\n"
        )
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(block)
