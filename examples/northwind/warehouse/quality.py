"""Declarative data-quality rules with block and warn severities."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import yaml

from warehouse.dims import scd2_overlap_count
from warehouse.sqlutil import ident, table_exists

_OPS = {">": ">", ">=": ">=", "<": "<", "<=": "<=", "=": "="}


def load_rules(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("rules file must be a mapping")
    return data


def _result(
    rule_id: str,
    table: str,
    severity: str,
    failures: int,
    detail: str,
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "table_name": table,
        "severity": severity,
        "passed": failures == 0,
        "failure_count": failures,
        "detail": detail,
    }


def _count(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> int:
    row = con.execute(sql, params or []).fetchone()
    return int(row[0]) if row else 0


def _grain(con: duckdb.DuckDBPyConnection, table: str, columns: list[str]) -> dict[str, Any]:
    table_name = ident(table)
    cols = ", ".join(ident(column) for column in columns)
    failures = _count(
        con,
        f"""
        SELECT COUNT(*) FROM (
            SELECT {cols}
            FROM {table_name}
            GROUP BY {cols}
            HAVING COUNT(*) > 1
        )
        """,
    )
    return _result(
        f"{table}_grain",
        table,
        "block",
        failures,
        f"grain ({', '.join(columns)}) must be unique",
    )


def _apply_table_rule(
    con: duckdb.DuckDBPyConnection,
    table: str,
    rule: dict[str, Any],
    *,
    as_of: str,
) -> dict[str, Any]:
    kind = rule["type"]
    rule_id = rule["id"]
    severity = rule.get("severity", "block")
    table_name = ident(table)
    if kind == "not_null":
        column = ident(rule["column"])
        failures = _count(con, f"SELECT COUNT(*) FROM {table_name} WHERE {column} IS NULL")
        detail = f"{rule['column']} is null"
    elif kind == "range":
        column = ident(rule["column"])
        clauses: list[str] = [f"{column} IS NOT NULL"]
        params: list[Any] = []
        if "min" in rule:
            clauses.append(f"{column} < ?")
            params.append(rule["min"])
        if "max" in rule:
            clauses.append(f"{column} > ?")
            params.append(rule["max"])
        failures = _count(
            con,
            f"SELECT COUNT(*) FROM {table_name} WHERE {' OR '.join(clauses[1:])}"
            if len(clauses) > 1
            else f"SELECT COUNT(*) FROM {table_name} WHERE {column} IS NULL",
            params,
        )
        detail = f"{rule['column']} outside {rule.get('min', '-inf')}..{rule.get('max', 'inf')}"
    elif kind == "allowed_values":
        column = ident(rule["column"])
        values = list(rule["values"])
        marks = ", ".join("?" for _ in values)
        failures = _count(
            con,
            f"SELECT COUNT(*) FROM {table_name} WHERE {column} NOT IN ({marks})",
            values,
        )
        detail = f"{rule['column']} not in allowed values"
    elif kind == "foreign_key":
        if not table_exists(con, rule["ref_table"]):
            return _result(
                rule_id,
                table,
                severity,
                0,
                f"reference table {rule['ref_table']} is not in this database; skipped",
            )
        column = ident(rule["column"])
        ref_table = ident(rule["ref_table"])
        ref_column = ident(rule["ref_column"])
        failures = _count(
            con,
            f"""
            SELECT COUNT(*)
            FROM {table_name} AS src
            LEFT JOIN {ref_table} AS ref ON src.{column} = ref.{ref_column}
            WHERE src.{column} IS NOT NULL AND ref.{ref_column} IS NULL
            """,
        )
        detail = f"{rule['column']} missing from {rule['ref_table']}.{rule['ref_column']}"
    elif kind == "compare":
        left = ident(rule["left"])
        right = ident(rule["right"])
        op = _OPS[rule["op"]]
        unless = rule.get("unless")
        unless_sql = ""
        if unless:
            unless_sql = f"AND COALESCE({ident(unless)}, FALSE) = FALSE"
        failures = _count(
            con,
            f"""
            SELECT COUNT(*) FROM {table_name}
            WHERE NOT ({left} {op} {right})
            {unless_sql}
            """,
        )
        detail = f"{rule['left']} {rule['op']} {rule['right']}"
    elif kind == "freshness":
        column = ident(rule["column"])
        failures = _count(
            con,
            f"""
            SELECT COUNT(*) FROM {table_name}
            WHERE CAST({column} AS TIMESTAMP) < CAST(? AS TIMESTAMP) - ? * INTERVAL 1 DAY
            """,
            [as_of, int(rule["max_age_days"])],
        )
        detail = f"{rule['column']} older than {rule['max_age_days']} days before {as_of}"
    elif kind == "scd2_overlap":
        failures = scd2_overlap_count(con, table, rule["key"])
        detail = f"overlapping SCD2 ranges on {rule['key']}"
    else:
        raise ValueError(f"unknown rule type: {kind}")
    return _result(rule_id, table, severity, failures, detail)


def run_rules(
    con: duckdb.DuckDBPyConnection,
    rules: dict[str, Any],
    *,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    """Evaluate table rules that exist in this database. Missing tables are skipped."""
    as_of_value = as_of or str(rules.get("as_of") or "2024-12-31")
    results: list[dict[str, Any]] = []
    for table, spec in (rules.get("tables") or {}).items():
        if not table_exists(con, table):
            continue
        grain = spec.get("grain") or []
        if grain:
            results.append(_grain(con, table, grain))
        for rule in spec.get("rules") or []:
            results.append(_apply_table_rule(con, table, rule, as_of=as_of_value))
    return results


def blocking_failures(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in results if row["severity"] == "block" and not row["passed"]]


def write_dq_results(
    con: duckdb.DuckDBPyConnection,
    results: list[dict[str, Any]],
    batch_id: str,
) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS dq_result (
            batch_id VARCHAR,
            rule_id VARCHAR,
            table_name VARCHAR,
            severity VARCHAR,
            passed BOOLEAN,
            failure_count BIGINT,
            detail VARCHAR
        )
        """
    )
    con.execute("DELETE FROM dq_result WHERE batch_id = ?", [batch_id])
    for row in results:
        con.execute(
            "INSERT INTO dq_result VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                batch_id,
                row["rule_id"],
                row["table_name"],
                row["severity"],
                row["passed"],
                row["failure_count"],
                row["detail"],
            ],
        )


def _truthy(value: object) -> bool:
    return value in (True, "true", "True", "1", 1, "yes")


def validate_row(row: dict[str, Any], rules: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Apply row-level rules. Used by the stream consumer and the batch loader."""
    problems: list[tuple[str, str]] = []
    for rule in rules:
        kind = rule["type"]
        rule_id = rule["id"]
        if kind == "not_null":
            value = row.get(rule["column"])
            if value is None or value == "":
                problems.append((rule_id, f"{rule['column']} is null"))
        elif kind == "range":
            raw = row.get(rule["column"])
            if raw is None or raw == "":
                continue
            number = float(raw)
            if "min" in rule and number < float(rule["min"]):
                problems.append((rule_id, f"{rule['column']} below {rule['min']}"))
            if "max" in rule and number > float(rule["max"]):
                problems.append((rule_id, f"{rule['column']} above {rule['max']}"))
        elif kind == "allowed_values":
            if str(row.get(rule["column"])) not in {str(item) for item in rule["values"]}:
                problems.append((rule_id, f"{rule['column']} is not allowed"))
        elif kind == "compare":
            if rule.get("unless") and _truthy(row.get(rule["unless"])):
                continue
            left = float(row[rule["left"]])
            right = float(row[rule["right"]])
            op = rule["op"]
            ok = (
                (op == "<=" and left <= right)
                or (op == "<" and left < right)
                or (op == ">=" and left >= right)
                or (op == ">" and left > right)
                or (op == "=" and left == right)
            )
            if not ok:
                problems.append((rule_id, f"{rule['left']} {op} {rule['right']} failed"))
        else:
            continue
    return problems


def event_rules(rules: dict[str, Any], event_type: str) -> list[dict[str, Any]]:
    events = rules.get("events") or {}
    spec = events.get(event_type) or {}
    return list(spec.get("rules") or [])
