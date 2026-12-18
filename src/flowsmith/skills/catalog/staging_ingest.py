"""Stage synthetic CSV extracts into DuckDB. Replace is idempotent. Append adds rows."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from flowsmith.skills.context import SkillContext, SkillError

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class StagingIngestInput(BaseModel):
    db_path: str
    data_dir: str
    tables: str = ""
    mode: Literal["replace", "append"] = "replace"


class StagingIngestOutput(BaseModel):
    rows: dict[str, int]
    tables: list[str]
    mode: str


def run(inputs: StagingIngestInput, ctx: SkillContext) -> StagingIngestOutput:
    data_dir = ctx.resolve(inputs.data_dir)
    if not data_dir.is_dir():
        raise SkillError(f"data dir is missing: {inputs.data_dir}")
    requested = [item.strip() for item in inputs.tables.split(",") if item.strip()]
    if not requested:
        requested = sorted(path.stem for path in data_dir.glob("*.csv"))
    connection = ctx.connect(inputs.db_path)
    rows: dict[str, int] = {}
    try:
        for name in requested:
            if not _IDENT.match(name):
                raise SkillError(f"table name is not an identifier: {name}")
            csv_path = data_dir / f"{name}.csv"
            if not csv_path.is_file():
                raise SkillError(f"missing extract: {csv_path.name}")
            table = f"stg_{name}"
            exists = connection.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                [table],
            ).fetchone()
            present = bool(exists and exists[0])
            if inputs.mode == "replace" or not present:
                connection.execute(
                    f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM read_csv_auto(?, header=true)",
                    [str(csv_path)],
                )
            else:
                connection.execute(
                    f"INSERT INTO {table} SELECT * FROM read_csv_auto(?, header=true)",
                    [str(csv_path)],
                )
            count = connection.execute(f"SELECT count(*) FROM {table}").fetchone()
            rows[name] = int(count[0] if count else 0)
    finally:
        connection.close()
    return StagingIngestOutput(rows=rows, tables=sorted(rows), mode=inputs.mode)


SPEC_NAME = "staging_ingest"
SPEC_VERSION = "1.0.0"
SPEC_DESCRIPTION = "Load synthetic CSV extracts into stg_ tables. replace reloads; append adds rows."
INPUTS = StagingIngestInput
OUTPUTS = StagingIngestOutput
ENTRY = run
