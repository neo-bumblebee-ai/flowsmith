"""Previous role identifiers.

Callers that still say scout, blueprint, forge, temper, anvil, or ignite are
mapped onto riya, ava, dev, tess, dex, and leo. Each old name logs one
deprecation line.
"""

from __future__ import annotations

import sys

# Alias table. The keys are the previous role identifiers.
ROLE_ALIASES = {
    "scout": "riya",
    "blueprint": "ava",
    "forge": "dev",
    "temper": "tess",
    "anvil": "dex",
    "ignite": "leo",
}

# Previous route tokens and the playbook id.
ROUTE_ALIASES = {
    "forge": "dev",
    "coder": "dev",
    "build": "dev",
    "blueprint": "ava",
    "architect": "ava",
    "design": "ava",
    "none": "none",
    "done": "none",
    "approved": "none",
    "pass": "none",
    "passed": "none",
    "": "none",
}

SKILL_ALIASES = {
    "forge_build": "dev_build",
}

_WARNED: set[str] = set()


def _note(old: str, new: str) -> None:
    if old in _WARNED or old == new:
        return
    _WARNED.add(old)
    print(f"deprecated role name {old}; use {new}", file=sys.stderr)


def canonical_role(name: str) -> str:
    """Map a config or CLI role onto the current id."""
    key = name.strip().lower()
    mapped = ROLE_ALIASES.get(key)
    if mapped is None:
        return key
    _note(key, mapped)
    return mapped


def canonical_route(token: str) -> str:
    """Map a review route onto dev, ava, or none."""
    key = token.strip().lower()
    mapped = ROUTE_ALIASES.get(key, key)
    if key in ROLE_ALIASES and mapped != key:
        _note(key, mapped)
    return mapped


def canonical_skill(name: str) -> str:
    """Map a role skill id onto the current playbook name."""
    mapped = SKILL_ALIASES.get(name)
    if mapped is None:
        return name
    _note(name, mapped)
    return mapped


def strip_role_artifact_prefix(relative: str) -> str:
    """Drop a leading role directory from a graded artifact path."""
    text = relative.replace("\\", "/")
    for old in ("dev/", "forge/"):
        if text.startswith(old):
            if old == "forge/":
                _note("forge", "dev")
            return text[len(old) :]
    return text
