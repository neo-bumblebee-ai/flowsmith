"""Group specs into waves: every spec in a wave needs only specs from earlier waves.

A spec needs another when its reference module or its reference tests import a
module the other spec builds. The project graph's ``depends_on`` edges come from
module imports only, so these needs are a superset of them.
"""

from __future__ import annotations

import ast
from pathlib import Path

from flowsmith.catalog import SCENARIOS


def _warehouse_imports(path: Path) -> set[str]:
    """Paths such as ``warehouse/dims.py`` that this Python file imports."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("warehouse."):
                found.add(f"warehouse/{node.module.split('.', 1)[1].replace('.', '/')}.py")
            elif node.module == "warehouse":
                found.update(f"warehouse/{alias.name}.py" for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("warehouse."):
                    found.add(f"warehouse/{alias.name.split('.', 1)[1].replace('.', '/')}.py")
    return found


def spec_dependencies(reference: Path) -> dict[str, set[str]]:
    """Each spec id and the spec ids it needs, read from the reference tree."""
    owner: dict[str, str] = {}
    for spec_id, scenario in SCENARIOS.items():
        for relative in (*scenario.files, *scenario.tests):
            owner.setdefault(relative, spec_id)
    needs: dict[str, set[str]] = {}
    for spec_id, scenario in SCENARIOS.items():
        found: set[str] = set()
        for relative in (*scenario.files, *scenario.tests):
            path = reference / relative
            if relative.endswith(".py") and path.is_file():
                found.update(owner[dep] for dep in _warehouse_imports(path) if dep in owner)
        if "tests/conftest.py" in owner:
            # Every spec's tests run with the shared conftest, so its owner comes first.
            found.add(owner["tests/conftest.py"])
        found.discard(spec_id)
        needs[spec_id] = found
    return needs


def plan_waves(spec_ids: list[str], needs: dict[str, set[str]]) -> list[list[str]]:
    """Waves of the given specs, each in the given order.

    A need on a spec that is not in ``spec_ids`` is ignored: that spec's reference
    modules are seeded or already present. A spec never shares a wave with a spec it
    needs, directly or through other planned specs.
    """
    planned = set(spec_ids)
    waiting = {spec_id: needs.get(spec_id, set()) & planned for spec_id in spec_ids}
    done: set[str] = set()
    waves: list[list[str]] = []
    while len(done) < len(spec_ids):
        wave = [spec_id for spec_id in spec_ids if spec_id not in done and waiting[spec_id] <= done]
        if not wave:
            stuck = sorted(spec_id for spec_id in spec_ids if spec_id not in done)
            raise ValueError(f"specs need each other in a cycle: {', '.join(stuck)}")
        waves.append(wave)
        done.update(wave)
    return waves
