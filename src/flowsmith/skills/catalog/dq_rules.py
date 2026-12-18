"""Read-only checks: required columns are present and the grain is unique."""

from __future__ import annotations

import re

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext, SkillError

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DqRulesInput(BaseModel):
    db_path: str
    table: str
    required_columns: str
    grain: str


class DqRulesOutput(BaseModel):
    passed: bool
    failure_count: int
    checks: list[str]


def run(inputs: DqRulesInput, ctx: SkillContext) -> DqRulesOutput:
    if not _IDENT.match(inputs.table):
        raise SkillError(f"table name is not an identifier: {inputs.table}")
    columns = [item.strip() for item in inputs.required_columns.split(",") if item.strip()]
    grain = [item.strip() for item in inputs.grain.split(",") if item.strip()]
    for name in columns + grain:
        if not _IDENT.match(name):
            raise SkillError(f"column name is not an identifier: {name}")
    connection = ctx.connect(inputs.db_path)
    checks: list[str] = []
    failures = 0
    try:
        present = {
            row[0]
            for row in connection.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                [inputs.table],
            ).fetchall()
        }
        for column in columns:
            if column not in present:
                failures += 1
                checks.append(f"missing column {column}")
                continue
            nulls = connection.execute(f"SELECT count(*) FROM {inputs.table} WHERE {column} IS NULL").fetchone()
            null_count = int(nulls[0] if nulls else 0)
            if null_count:
                failures += null_count
                checks.append(f"{column} has {null_count} nulls")
        if grain and all(column in present for column in grain):
            keys = ", ".join(grain)
            dupes = connection.execute(
                f"SELECT count(*) FROM (SELECT {keys} FROM {inputs.table} GROUP BY {keys} HAVING count(*) > 1)"
            ).fetchone()
            dupe_count = int(dupes[0] if dupes else 0)
            if dupe_count:
                failures += dupe_count
                checks.append(f"grain {keys} has {dupe_count} duplicate keys")
    finally:
        connection.close()
    return DqRulesOutput(passed=failures == 0, failure_count=failures, checks=checks)


SPEC_NAME = "dq_rules"
SPEC_VERSION = "1.0.0"
SPEC_DESCRIPTION = "Check required columns and grain uniqueness. Read-only and idempotent."
INPUTS = DqRulesInput
OUTPUTS = DqRulesOutput
ENTRY = run
