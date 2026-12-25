"""The callable skill registry and its workspace guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowsmith.skills import (
    DuplicateSkillError,
    SkillContext,
    SkillDefinition,
    execute,
    get_registry,
)
from flowsmith.skills.registry import Registry
from flowsmith.tracing import Tracer


def _csv(directory: Path, name: str, rows: list[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.csv").write_text("id,name\n" + "\n".join(rows) + "\n", encoding="utf-8")


def test_registry_lists_versions_and_rejects_duplicates() -> None:
    registry = get_registry()
    names = {skill.name for skill in registry.list()}
    assert names == {"staging_ingest", "star_schema_build", "dq_rules", "idempotent_restart"}
    staging = registry.get("staging_ingest")
    assert staging.version == "1.0.0"
    assert registry.get("staging_ingest@1.0.0") is staging
    with pytest.raises(DuplicateSkillError):
        registry.register(
            SkillDefinition(
                name="staging_ingest",
                version="1.0.0",
                description="again",
                inputs=staging.inputs,
                outputs=staging.outputs,
                run=staging.run,
            )
        )
    fresh = Registry()
    fresh.register(
        SkillDefinition(
            name="demo",
            version="1.0.0",
            description="first",
            inputs=staging.inputs,
            outputs=staging.outputs,
            run=staging.run,
        )
    )
    with pytest.raises(DuplicateSkillError):
        fresh.register(
            SkillDefinition(
                name="demo",
                version="1.0.0",
                description="second",
                inputs=staging.inputs,
                outputs=staging.outputs,
                run=staging.run,
            )
        )


def test_staging_ingest_replace_and_append_differ(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _csv(data, "policyholders", ["1,Ada", "2,Bea"])
    ctx = SkillContext(tmp_path)
    trace = Tracer(tmp_path / "trace.jsonl", "skills")
    first, first_record = execute(
        "staging_ingest",
        {"db_path": "warehouse.duckdb", "data_dir": "data", "tables": "policyholders", "mode": "replace"},
        ctx,
        trace,
    )
    second, second_record = execute(
        "staging_ingest",
        {"db_path": "warehouse.duckdb", "data_dir": "data", "tables": "policyholders", "mode": "append"},
        ctx,
        trace,
    )
    assert first.rows == {"policyholders": 2}  # type: ignore[attr-defined]
    assert second.rows == {"policyholders": 4}  # type: ignore[attr-defined]
    assert first.mode == "replace"  # type: ignore[attr-defined]
    assert second.mode == "append"  # type: ignore[attr-defined]
    assert first_record.status == "ok"
    assert first_record.inputs_hash != second_record.inputs_hash
    assert first_record.skill == "staging_ingest"
    assert "skill" in (tmp_path / "trace.jsonl").read_text(encoding="utf-8")


def test_skill_path_cannot_escape_the_workspace(tmp_path: Path) -> None:
    ctx = SkillContext(tmp_path)
    with pytest.raises(Exception, match="escapes"):
        ctx.resolve("../outside.duckdb")
