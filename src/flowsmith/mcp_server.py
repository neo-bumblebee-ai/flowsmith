"""MCP server: workspace files, pytest, and read-only DuckDB SQL.

Run with ``python -m flowsmith.mcp_server``. Stdout is the protocol stream.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import duckdb
from mcp.server.mcpserver import MCPServer

from flowsmith.guardrails import check_command, check_path, check_secrets, check_sql
from flowsmith.policy import load_policy

_WORKSPACE = Path(os.environ["FLOWSMITH_WORKSPACE"]).resolve()
_POLICY = load_policy(Path(os.environ["FLOWSMITH_POLICY"]))
server = MCPServer("flowsmith", log_level="ERROR")


def _skip(path: Path) -> bool:
    parts = set(path.parts)
    return bool(parts & {".git", "__pycache__", ".pytest_cache", ".factory-home", ".venv"})


@server.tool(description="List files inside the workspace.")
def list_files(relative_dir: str = ".") -> str:
    """Return a JSON list of relative paths."""
    check = check_path(_POLICY, _WORKSPACE, relative_dir or ".", write=False)
    if not check.allowed:
        raise ValueError(check.reason)
    root = (_WORKSPACE / (relative_dir or ".")).resolve()
    found: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or _skip(path.relative_to(_WORKSPACE)):
            continue
        found.append(path.relative_to(_WORKSPACE).as_posix())
    return json.dumps(found)


@server.tool(description="Read a UTF-8 file inside the workspace.")
def read_file(path: str) -> str:
    """Return file text, capped at 100_000 characters."""
    check = check_path(_POLICY, _WORKSPACE, path, write=False)
    if not check.allowed:
        raise ValueError(check.reason)
    target = (_WORKSPACE / path).resolve()
    if not target.is_file():
        raise ValueError(f"not a file: {path}")
    return target.read_text(encoding="utf-8")[:100_000]


@server.tool(description="Write a file inside the workspace allowlist.")
def write_file(path: str, content: str) -> str:
    """Create or replace a file after path and secret checks."""
    path_decision = check_path(_POLICY, _WORKSPACE, path, write=True)
    if not path_decision.allowed:
        raise ValueError(path_decision.reason)
    secret_decision = check_secrets(_POLICY, content, label=path)
    if not secret_decision.allowed:
        raise ValueError(secret_decision.reason)
    target = (_WORKSPACE / path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return json.dumps({"ok": True, "path": path, "bytes": len(content.encode("utf-8"))})


@server.tool(description="Run pytest in the workspace. No other command is allowed.")
def run_tests() -> str:
    """Execute python -m pytest and return a JSON report."""
    argv = [sys.executable, "-m", "pytest", "-q", "--tb=long"]
    command = check_command(_POLICY, argv)
    if not command.allowed:
        raise ValueError(command.reason)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(_WORKSPACE),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": str(_WORKSPACE / ".factory-home"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    (_WORKSPACE / ".factory-home").mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        argv,
        cwd=_WORKSPACE,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    output = (completed.stdout + "\n" + completed.stderr)[-8000:]
    return json.dumps(
        {
            "passed": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": output,
        }
    )


@server.tool(description="Run one read-only DuckDB query against workspace files.")
def query_sql(sql: str) -> str:
    """Return up to 20 rows as JSON. Mutations are rejected."""
    checked = check_sql(_POLICY, sql, _WORKSPACE)
    if not checked.allowed:
        raise ValueError(checked.reason)
    con = duckdb.connect()
    try:
        cursor = con.execute(sql)
        rows = cursor.fetchmany(20)
        columns = [item[0] for item in cursor.description or []]
    finally:
        con.close()
    return json.dumps({"columns": columns, "rows": rows}, default=str)


@server.tool(description="List callable data-engineering skills: name, version, and description.")
def list_skills() -> str:
    """Return the registered skills. No model call."""
    from flowsmith.skills import get_registry

    rows = [
        {"name": skill.name, "version": skill.version, "description": skill.description}
        for skill in get_registry().list()
    ]
    return json.dumps(rows)


@server.tool(description="Run one registered skill. inputs is a JSON object of the skill's fields.")
def run_skill(name: str, inputs: str) -> str:
    """Execute a skill inside the workspace. Local DuckDB only."""
    from flowsmith.skills import SkillContext, execute

    payload = json.loads(inputs)
    if not isinstance(payload, dict):
        raise ValueError("inputs must be a JSON object")
    output, record = execute(name, payload, SkillContext(_WORKSPACE, _POLICY.allow_write_globs))
    return json.dumps({"output": output.model_dump(), "record": record.model_dump()})


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.ERROR)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
