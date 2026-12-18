"""Short playbooks Dev and Tess load for a spec and for the latest failure."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class LibrarySkill:
    name: str
    applies_to: tuple[str, ...]
    body: str


def load_library(root: Path) -> list[LibrarySkill]:
    """Read every markdown playbook in ``root``. Missing directory means no skills."""
    if not root.is_dir():
        return []
    skills: list[LibrarySkill] = []
    for path in sorted(root.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        meta: dict[str, object] = {}
        body = text
        if text.startswith("---"):
            _marker, raw, body = text.split("---", 2)
            loaded = yaml.safe_load(raw) or {}
            if isinstance(loaded, dict):
                meta = loaded
        name = str(meta.get("name") or path.stem)
        raw_applies = meta.get("applies_to") or []
        if isinstance(raw_applies, str):
            applies = (raw_applies,)
        else:
            applies = tuple(str(item) for item in raw_applies)
        skills.append(LibrarySkill(name=name, applies_to=applies, body=body.strip()))
    return skills


def select_library(
    root: Path,
    *,
    spec_id: str,
    spec_text: str,
    failure: str = "",
) -> list[LibrarySkill]:
    """Skills whose spec name matches, or whose keyword is in the spec or the failure."""
    spec_hay = f"{spec_id}\n{spec_text}".lower()
    fail_hay = failure.lower()
    chosen: list[LibrarySkill] = []
    for skill in load_library(root):
        for token in skill.applies_to:
            needle = token.lower()
            if not needle:
                continue
            if needle == spec_id.lower() or needle in spec_hay or (fail_hay and needle in fail_hay):
                chosen.append(skill)
                break
    return chosen


def render_skills(skills: list[LibrarySkill]) -> str:
    """Prompt block. Empty when nothing matched."""
    if not skills:
        return ""
    parts = ["## Playbooks", "Follow these. Do not repeat the mistake each one names."]
    for skill in skills:
        parts.append(f"### {skill.name}\n{skill.body}")
    return "\n\n".join(parts)
