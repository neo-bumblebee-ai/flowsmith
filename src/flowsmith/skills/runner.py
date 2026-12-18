"""Execute a named skill and record the run."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext
from flowsmith.skills.registry import SkillDefinition, get_registry
from flowsmith.tracing import Tracer


class RunRecord(BaseModel):
    skill: str
    version: str
    inputs_hash: str
    duration_ms: float
    status: str


def inputs_hash(data: dict[str, Any]) -> str:
    payload = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def execute(
    name: str,
    inputs: dict[str, Any],
    ctx: SkillContext,
    tracer: Tracer | None = None,
) -> tuple[BaseModel, RunRecord]:
    spec = get_registry().get(name)
    model = spec.inputs.model_validate(inputs)
    started = time.perf_counter()
    status = "ok"
    try:
        output = spec.run(model, ctx)
    except Exception:
        status = "error"
        _record(spec, inputs, started, status, tracer)
        raise
    record = _record(spec, inputs, started, status, tracer)
    return output, record


def execute_batch(
    name: str,
    batch: list[dict[str, Any]],
    ctx: SkillContext,
    tracer: Tracer | None = None,
) -> list[tuple[BaseModel, RunRecord]]:
    return [execute(name, item, ctx, tracer) for item in batch]


def _record(
    spec: SkillDefinition,
    inputs: dict[str, Any],
    started: float,
    status: str,
    tracer: Tracer | None,
) -> RunRecord:
    record = RunRecord(
        skill=spec.name,
        version=spec.version,
        inputs_hash=inputs_hash(inputs),
        duration_ms=(time.perf_counter() - started) * 1000,
        status=status,
    )
    if tracer is not None:
        tracer.event(
            "skill",
            spec.name,
            ok=status == "ok",
            duration_ms=record.duration_ms,
            detail=record.model_dump(),
        )
    return record
