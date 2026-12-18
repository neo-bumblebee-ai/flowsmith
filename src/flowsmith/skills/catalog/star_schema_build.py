"""Build one conformed table from a staging table. The load replaces the destination."""

from __future__ import annotations

import re

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext, SkillError

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class StarSchemaInput(BaseModel):
    db_path: str
    source_table: str
    natural_key: str
    dest_table: str


class StarSchemaOutput(BaseModel):
    dest_table: str
    rows: int


def run(inputs: StarSchemaInput, ctx: SkillContext) -> StarSchemaOutput:
    for name in (inputs.source_table, inputs.natural_key, inputs.dest_table):
        if not _IDENT.match(name):
            raise SkillError(f"identifier is not allowed: {name}")
    connection = ctx.connect(inputs.db_path)
    try:
        connection.execute(
            f"CREATE OR REPLACE TABLE {inputs.dest_table} AS "
            f"SELECT * EXCLUDE (rn) FROM ("
            f"SELECT *, row_number() OVER (PARTITION BY {inputs.natural_key} ORDER BY {inputs.natural_key}) AS rn "
            f"FROM {inputs.source_table}) WHERE rn = 1"
        )
        count = connection.execute(f"SELECT count(*) FROM {inputs.dest_table}").fetchone()
    finally:
        connection.close()
    return StarSchemaOutput(dest_table=inputs.dest_table, rows=int(count[0] if count else 0))


SPEC_NAME = "star_schema_build"
SPEC_VERSION = "1.0.0"
SPEC_DESCRIPTION = "Build one conformed dimension from a staging table, one row per natural key."
INPUTS = StarSchemaInput
OUTPUTS = StarSchemaOutput
ENTRY = run
