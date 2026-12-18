"""Discover versioned skills and reject duplicates."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext


@dataclass(frozen=True)
class SkillDefinition:
    name: str
    version: str
    description: str
    inputs: type[BaseModel]
    outputs: type[BaseModel]
    run: Callable[[BaseModel, SkillContext], BaseModel]


class DuplicateSkillError(ValueError):
    pass


class SkillNotFoundError(KeyError):
    pass


class Registry:
    def __init__(self) -> None:
        self._by_version: dict[tuple[str, str], SkillDefinition] = {}
        self._latest: dict[str, str] = {}

    def register(self, skill: SkillDefinition) -> None:
        key = (skill.name, skill.version)
        if key in self._by_version:
            raise DuplicateSkillError(f"duplicate skill {skill.name}@{skill.version}")
        self._by_version[key] = skill
        current = self._latest.get(skill.name)
        if current is None or _version_key(skill.version) >= _version_key(current):
            self._latest[skill.name] = skill.version

    def list(self) -> list[SkillDefinition]:
        return [self._by_version[(name, version)] for name, version in sorted(self._latest.items())]

    def get(self, name: str) -> SkillDefinition:
        if "@" in name:
            skill_name, version = name.split("@", 1)
            found = self._by_version.get((skill_name, version))
            if found is None:
                raise SkillNotFoundError(f"no skill {name}")
            return found
        version = self._latest.get(name)
        if version is None:
            raise SkillNotFoundError(f"no skill {name}")
        return self._by_version[(name, version)]


def _version_key(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


_REGISTRY: Registry | None = None


def get_registry() -> Registry:
    global _REGISTRY
    if _REGISTRY is None:
        registry = Registry()
        from flowsmith.skills.catalog import register_all

        register_all(registry)
        _REGISTRY = registry
    return _REGISTRY
