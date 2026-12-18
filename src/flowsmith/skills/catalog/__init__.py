"""Built-in data-engineering skills. Synthetic Northwind data and local DuckDB only."""

from __future__ import annotations

from flowsmith.skills.catalog import dq_rules, idempotent_restart, staging_ingest, star_schema_build
from flowsmith.skills.registry import Registry, SkillDefinition


def _spec(module: object) -> SkillDefinition:
    return SkillDefinition(
        name=str(module.SPEC_NAME),
        version=str(module.SPEC_VERSION),
        description=str(module.SPEC_DESCRIPTION),
        inputs=module.INPUTS,
        outputs=module.OUTPUTS,
        run=module.ENTRY,
    )


def register_all(registry: Registry) -> None:
    for module in (staging_ingest, star_schema_build, dq_rules, idempotent_restart):
        registry.register(_spec(module))
