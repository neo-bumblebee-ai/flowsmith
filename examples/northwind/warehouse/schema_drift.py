"""Detect schema drift in a CSV extract and decide whether to load it."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from warehouse.sqlutil import ident


class SchemaBlocked(ValueError):
    """Raised when drift makes a load unsafe."""


@dataclass
class DriftReport:
    added: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    reordered: bool = False
    bad_types: dict[str, int] = field(default_factory=dict)


def _header(csv_path: Path) -> list[str]:
    with csv_path.open(newline="", encoding="utf-8") as handle:
        return [name.strip() for name in next(csv.reader(handle))]


def _stage_all_varchar(con: duckdb.DuckDBPyConnection, csv_path: Path, view: str) -> None:
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE {ident(view)} AS SELECT * FROM read_csv_auto(?, header=true, all_varchar=true)",
        [str(csv_path)],
    )


def detect_drift(con: duckdb.DuckDBPyConnection, csv_path: Path, expected: dict[str, str]) -> DriftReport:
    """Compare a CSV header and values with ``expected`` (column to DuckDB type)."""
    header = _header(csv_path)
    report = DriftReport(
        added=sorted(set(header) - set(expected)),
        missing=sorted(set(expected) - set(header)),
    )
    shared_expected = [name for name in expected if name in header]
    shared_actual = [name for name in header if name in expected]
    report.reordered = shared_expected != shared_actual
    _stage_all_varchar(con, csv_path, "_drift_probe")
    for name in shared_expected:
        column = ident(name)
        bad = con.execute(
            f"SELECT COUNT(*) FROM _drift_probe WHERE {column} IS NOT NULL AND {column} <> '' "
            f"AND TRY_CAST({column} AS {expected[name]}) IS NULL"
        ).fetchone()[0]  # type: ignore[index]
        if bad:
            report.bad_types[name] = bad
    return report


def decide(report: DriftReport, *, required: set[str]) -> str:
    """Return ``block``, ``warn``, or ``accept``.

    Block when a required column is missing or any value fails its type. Warn when
    columns were added or an optional column is missing. Reordering alone is accepted.
    """
    if set(report.missing) & required or report.bad_types:
        return "block"
    if report.added or report.missing:
        return "warn"
    return "accept"


def load_with_drift(
    con: duckdb.DuckDBPyConnection,
    table: str,
    csv_path: Path,
    expected: dict[str, str],
    *,
    required: set[str],
    batch_id: str,
) -> dict:
    """Load ``csv_path`` into ``table`` using only ``expected`` columns and log the drift.

    Added columns are dropped. Missing optional columns load as NULL. A blocked load
    raises ``SchemaBlocked``, leaves ``table`` untouched, and is still logged.
    """
    report = detect_drift(con, csv_path, expected)
    decision = decide(report, required=required)
    con.execute(
        "CREATE TABLE IF NOT EXISTS dq_schema_drift (batch_id VARCHAR, table_name VARCHAR, decision VARCHAR, "
        "added VARCHAR, missing VARCHAR, reordered BOOLEAN)"
    )
    con.execute(
        "INSERT INTO dq_schema_drift VALUES (?, ?, ?, ?, ?, ?)",
        [batch_id, table, decision, ",".join(report.added), ",".join(report.missing), report.reordered],
    )
    if decision == "block":
        detail = ", ".join(report.missing) or ", ".join(f"{k} ({v} bad)" for k, v in report.bad_types.items())
        raise SchemaBlocked(f"{table}: {detail}")
    _stage_all_varchar(con, csv_path, "_drift_load")
    present = set(_header(csv_path))
    select = ", ".join(
        f"CAST(NULLIF({ident(name)}, '') AS {kind}) AS {ident(name)}"
        if name in present
        else f"CAST(NULL AS {kind}) AS {ident(name)}"
        for name, kind in expected.items()
    )
    con.execute(f"CREATE OR REPLACE TABLE {ident(table)} AS SELECT {select} FROM _drift_load")
    rows = con.execute(f"SELECT COUNT(*) FROM {ident(table)}").fetchone()[0]  # type: ignore[index]
    return {"decision": decision, "rows": rows}
