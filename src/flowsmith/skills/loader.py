"""Load versioned SKILL.md packs on demand."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


@dataclass(frozen=True)
class Skill:
    name: str
    version: str
    body: str
    path: Path


def load_skill(root: Path, name: str) -> Skill:
    if not _NAME.match(name):
        raise ValueError(f"skill name is not a safe identifier: {name}")
    path = root / name / "SKILL.md"
    if not path.exists():
        raise FileNotFoundError(f"skill pack not found: {path}")
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        _, raw, body = text.split("---", 2)
        loaded = yaml.safe_load(raw) or {}
        meta = {str(key): str(value) for key, value in loaded.items()}
    return Skill(
        name=meta.get("name", name),
        version=meta.get("version", "0"),
        body=body.strip(),
        path=path,
    )


def load_skills(root: Path, names: list[str]) -> list[Skill]:
    """Load only the named packs. Callers must not scan the whole skills directory."""
    return [load_skill(root, name) for name in names]
