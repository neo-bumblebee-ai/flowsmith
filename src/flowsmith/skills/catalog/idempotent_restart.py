"""Reload a CSV into a table by key. A second run with the same file does not add rows."""

from __future__ import annotations

import re

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext, SkillError

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class RestartInput(BaseModel):
    db_path: str
    table: str
    key_column: str
    csv_path: str


class RestartOutput(BaseModel):
    table: str
    rows: int


def run(inputs: RestartInput, ctx: SkillContext) -> RestartOutput:
    for name in (inputs.table, inputs.key_column):
        if not _IDENT.match(name):
            raise SkillError(f"identifier is not allowed: {name}")
    csv_path = ctx.resolve(inputs.csv_path)
    connection = ctx.connect(inputs.db_path)
    try:
        exists = connection.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
            [inputs.table],
        ).fetchone()
        if not exists or not exists[0]:
            connection.execute(
                f"CREATE TABLE {inputs.table} AS SELECT * FROM read_csv_auto(?, header=true)",
                [str(csv_path)],
            )
        else:
            connection.execute(
                f"DELETE FROM {inputs.table} WHERE {inputs.key_column} IN "
                f"(SELECT {inputs.key_column} FROM read_csv_auto(?, header=true))",
                [str(csv_path)],
            )
            connection.execute(
                f"INSERT INTO {inputs.table} SELECT * FROM read_csv_auto(?, header=true)",
                [str(csv_path)],
            )
        count = connection.execute(f"SELECT count(*) FROM {inputs.table}").fetchone()
    finally:
        connection.close()
    return RestartOutput(table=inputs.table, rows=int(count[0] if count else 0))


SPEC_NAME = "idempotent_restart"
SPEC_VERSION = "1.0.0"
SPEC_DESCRIPTION = "Reload rows by key so a restart replaces matches instead of duplicating them."
INPUTS = RestartInput
OUTPUTS = RestartOutput
ENTRY = run
