"""Workspace guard for a skill run. Local DuckDB only. No shell and no network."""

from __future__ import annotations

from pathlib import Path

import duckdb

from flowsmith.guardrails import glob_match


class SkillError(ValueError):
    pass


class SkillContext:
    def __init__(self, workspace: Path, allow_globs: list[str] | None = None) -> None:
        self.workspace = workspace.resolve()
        self.allow_globs = allow_globs or [
            "**/*.duckdb",
            "**/*.csv",
            "data/**",
            "warehouse/**/*.py",
            "sql/**/*.sql",
            "dq/**/*.yaml",
            "dq/**/*.yml",
        ]

    def resolve(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            path = self.workspace / path
        resolved = path.resolve()
        if not resolved.is_relative_to(self.workspace):
            raise SkillError(f"path escapes the workspace: {raw}")
        if resolved.is_dir():
            return resolved
        relative = resolved.relative_to(self.workspace).as_posix()
        if relative not in {".", ""} and not any(glob_match(relative, pattern) for pattern in self.allow_globs):
            raise SkillError(f"{relative} is outside the skill path allowlist")
        return resolved

    def connect(self, raw: str) -> duckdb.DuckDBPyConnection:
        path = self.resolve(raw)
        if path.suffix != ".duckdb":
            raise SkillError("DuckDB files must use a .duckdb suffix")
        path.parent.mkdir(parents=True, exist_ok=True)
        return duckdb.connect(str(path))
