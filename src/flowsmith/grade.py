"""Grade a Dev artifact directory with the hidden reference tests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from flowsmith.aliases import strip_role_artifact_prefix
from flowsmith.catalog import SCENARIOS
from flowsmith.live import seed_missing_dependencies
from flowsmith.loop import copy_skeleton


def grade_artifacts(spec_id: str, artifacts: Path, project_root: Path) -> tuple[int, int, str]:
    """Copy artifacts onto a Northwind skeleton and run that spec's hidden tests.

    Returns passed count, failed count, and the pytest output.
    """
    if spec_id not in SCENARIOS:
        raise ValueError(f"{spec_id} is not a bundled scenario")
    if not _dev_sources(artifacts):
        message = "no Dev output to grade"
        if artifacts.is_dir():
            (artifacts / "grade.txt").write_text(message + "\n", encoding="utf-8")
        return 0, 0, message
    scenario = SCENARIOS[spec_id]
    reference = project_root / "examples" / "northwind"
    with tempfile.TemporaryDirectory(prefix="flowsmith-grade-") as temporary:
        workspace = Path(temporary) / "workspace"
        copy_skeleton(reference, workspace)
        seed_missing_dependencies(workspace, reference, spec_id, set())
        _overlay(artifacts, workspace)
        for relative in scenario.tests:
            source = reference / relative
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        tests = [relative for relative in scenario.tests if relative.endswith(".py") and "conftest" not in relative]
        env = os.environ.copy()
        env["COLUMNS"] = "240"
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--tb=line", *tests],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
    output = (proc.stdout or "") + (proc.stderr or "")
    passed = _count(output, "passed")
    failed = _count(output, "failed") + _count(output, "error")
    if proc.returncode != 0 and failed == 0:
        failed = 1
    failures = failure_lines(output)
    summary = f"{spec_id}: {passed} passed, {failed} failed"
    report = summary + "\n" + "\n".join(failures)
    if output.strip():
        report += "\n\n" + output
    (artifacts / "grade.txt").write_text(report.rstrip() + "\n", encoding="utf-8")
    return passed, failed, output


def _dev_sources(artifacts: Path) -> list[Path]:
    if not artifacts.is_dir():
        return []
    return [
        path
        for path in artifacts.rglob("*")
        if path.is_file() and path.name != "grade.txt" and path.suffix in {".py", ".yaml", ".yml", ".sql"}
    ]


def _overlay(artifacts: Path, workspace: Path) -> None:
    if not artifacts.is_dir():
        raise ValueError(f"artifacts directory does not exist: {artifacts}")
    for path in artifacts.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in {".py", ".yaml", ".yml", ".sql"}:
            continue
        relative = strip_role_artifact_prefix(path.relative_to(artifacts).as_posix())
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")


def failure_lines(output: str) -> list[str]:
    """Pytest lines that name a failing test and its short error."""
    named = [line.strip() for line in output.splitlines() if line.strip().startswith(("FAILED ", "ERROR "))]
    if named:
        return named
    short = []
    for line in output.splitlines():
        stripped = line.strip()
        if re.search(r"\.py:\d+:", stripped) and ("Error" in stripped or "Failed" in stripped):
            short.append(stripped)
    return short


def _count(output: str, word: str) -> int:
    found = re.findall(rf"(\d+) {word}", output)
    if not found:
        return 0
    return int(found[-1])
