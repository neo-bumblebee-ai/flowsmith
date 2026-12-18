"""Deterministic Ruff fix and check. No model calls and no budget steps."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from flowsmith.guardrails import check_command
from flowsmith.models import GuardrailDecision

# Same rules the reference warehouse passes. Line length is 120, not Ruff's default 88.
RUFF_CONFIG = """\
line-length = 120
target-version = "py311"

[lint]
select = ["E", "F", "I", "UP", "B"]
"""

_CONFIG_NAME = "flowsmith-ruff.toml"
_DIAGNOSTIC = re.compile(r"^(.*?):(\d+):\d+:\s+([A-Z]\d+)\s+(.*)$")


def ensure_config(workspace: Path) -> str:
    """Write the pinned Ruff config into the workspace and return its relative path."""
    path = workspace / _CONFIG_NAME
    if not path.is_file() or path.read_text(encoding="utf-8") != RUFF_CONFIG:
        path.write_text(RUFF_CONFIG, encoding="utf-8")
    return _CONFIG_NAME


def autofix(policy: object, workspace: Path, paths: list[str]) -> None:
    """Run ``ruff check --fix`` and ``ruff format`` on ``paths``. Failures are ignored."""
    if not paths:
        return
    config = ensure_config(workspace)
    base = [sys.executable, "-m", "ruff", "--config", config]
    for extra in (["check", "--fix", *paths], ["format", *paths]):
        _run(policy, workspace, [*base, *extra])


def check(policy: object, workspace: Path, paths: list[str]) -> tuple[GuardrailDecision, bool, str]:
    """Return the allowlist decision, whether Ruff is clean, and ``file:line CODE message`` lines."""
    if not paths:
        command = check_command(policy, [sys.executable, "-m", "ruff", "check"])  # type: ignore[arg-type]
        return command, True, ""
    config = ensure_config(workspace)
    argv = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--config",
        config,
        "--output-format",
        "concise",
        *paths,
    ]
    command = check_command(policy, argv)  # type: ignore[arg-type]
    if not command.allowed:
        return command, False, command.reason
    completed = _spawn(workspace, argv)
    text = diagnostics(completed.stdout if completed else "")
    ok = completed is not None and completed.returncode == 0
    if not ok and not text and completed is not None:
        text = (completed.stderr or completed.stdout or "ruff failed").strip()
    return command, ok, text


def lint_source(path: str, content: str) -> tuple[str, list[str]]:
    """Fix and format one source string. Remaining diagnostics are unfixable findings."""
    config = _stdin_config()
    fixed = _stdin(config, ["check", "--fix", "--stdin-filename", path, "-"], content)
    formatted = _stdin(config, ["format", "--stdin-filename", path, "-"], fixed)
    proc = _stdin_proc(config, ["check", "--output-format", "concise", "--stdin-filename", path, "-"], formatted)
    if proc.returncode == 0:
        return formatted, []
    text = diagnostics(proc.stdout)
    return formatted, (text.splitlines() if text else ["ruff failed"])


def diagnostics(output: str) -> str:
    """Keep ``file:line CODE message`` lines from Ruff's concise format."""
    kept: list[str] = []
    for raw in output.splitlines():
        match = _DIAGNOSTIC.match(raw.strip())
        if match:
            kept.append(f"{match.group(1)}:{match.group(2)} {match.group(3)} {match.group(4)}")
    return "\n".join(kept)


def summarize(text: str) -> str:
    """Short log fragment such as ``ruff failed: E501 x2, F401 x1``."""
    codes = re.findall(r"(?m)^[^:\n]+:\d+ ([A-Z]\d+)", text)
    if not codes:
        return "ruff failed"
    counts = Counter(codes)
    parts = [f"{code} x{count}" for code, count in sorted(counts.items())]
    return "ruff failed: " + ", ".join(parts)


def _stdin_config() -> Path:
    path = Path(os.environ.get("TMPDIR", "/tmp")) / "flowsmith-ruff.toml"
    if not path.is_file() or path.read_text(encoding="utf-8") != RUFF_CONFIG:
        path.write_text(RUFF_CONFIG, encoding="utf-8")
    return path


def _stdin(config: Path, args: list[str], content: str) -> str:
    proc = _stdin_proc(config, args, content)
    if proc.stdout.strip():
        return proc.stdout if proc.stdout.endswith("\n") or not content.endswith("\n") else proc.stdout
    return content


def _stdin_proc(config: Path, args: list[str], content: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [sys.executable, "-m", "ruff", "--config", str(config), *args],
            input=content,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args, 1, "", "ruff failed")


def _run(policy: object, workspace: Path, argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    command = check_command(policy, argv)  # type: ignore[arg-type]
    if not command.allowed:
        return None
    return _spawn(workspace, argv)


def _spawn(workspace: Path, argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    home = workspace / ".factory-home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(workspace),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    try:
        return subprocess.run(
            argv,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
