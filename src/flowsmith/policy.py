"""Load guardrails.yaml into a typed policy."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class SecretPattern(BaseModel):
    name: str
    pattern: str

    def compiled(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


class Policy(BaseModel):
    allow_write_globs: list[str]
    deny_globs: list[str]
    command_allowlist: list[list[str]]
    max_diff_bytes: int = 200_000
    max_steps: int = 48
    max_iterations: int = 3
    plan_max_rounds: int = 3
    # Rounds in which an LLM plan reviewer may send the plan back. Later rounds use the deterministic check only.
    plan_review_blocking_rounds: int = 1
    max_tokens: int = 200_000
    plan_token_budget: int = 200_000
    max_cost_usd: float = 2.0
    require_human_approval: bool = True
    secret_patterns: list[SecretPattern] = Field(default_factory=list)


def load_policy(path: Path) -> Policy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping")
    return Policy.model_validate(data)


def find_repo_root(start: Path | None = None) -> Path:
    """Walk parents until a directory contains guardrails.yaml and pyproject.toml."""
    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "guardrails.yaml").exists() and (candidate / "pyproject.toml").exists():
            return candidate
    return current
