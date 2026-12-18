"""Grade command runs the hidden tests against Dev's files."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from flowsmith.cli import app
from flowsmith.grade import failure_lines, grade_artifacts
from flowsmith.policy import find_repo_root

runner = CliRunner()


def _stage(directory: Path, broken: bool) -> None:
    root = find_repo_root() / "examples" / "northwind"
    for name in ("sqlutil.py", "staging.py"):
        target = directory / "warehouse" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        text = (root / "warehouse" / name).read_text(encoding="utf-8")
        if broken and name == "sqlutil.py":
            text = "def ident(name: str) -> str:\n    return name\n"
        target.write_text(text, encoding="utf-8")


def test_grade_passes_reference_files_and_fails_a_broken_module(tmp_path: Path) -> None:
    good = tmp_path / "good"
    _stage(good, broken=False)
    passed, failed, _output = grade_artifacts("staging_ingest", good, find_repo_root())
    assert failed == 0
    assert passed > 0
    bad = tmp_path / "bad"
    _stage(bad, broken=True)
    passed, failed, output = grade_artifacts("staging_ingest", bad, find_repo_root())
    assert failed > 0
    assert passed == 0 or failed > 0
    lines = failure_lines(output)
    assert lines
    assert any("test_" in line for line in lines)
    saved = (bad / "grade.txt").read_text(encoding="utf-8")
    assert "staging_ingest:" in saved
    assert lines[0] in saved


def test_grade_says_when_dev_wrote_nothing(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    passed, failed, output = grade_artifacts("staging_ingest", empty, find_repo_root())
    assert (passed, failed) == (0, 0)
    assert output.strip() == "no Dev output to grade"
    assert (empty / "grade.txt").read_text(encoding="utf-8").strip() == "no Dev output to grade"
    missing = tmp_path / "missing"
    result = runner.invoke(app, ["grade", "--spec", "staging_ingest", "--artifacts", str(missing)])
    assert result.exit_code == 1
    assert result.stdout.strip() == "no Dev output to grade"
    assert "Traceback" not in result.stdout
    assert "Traceback" not in result.stderr


def test_grade_command_prints_counts(tmp_path: Path) -> None:
    _stage(tmp_path / "dev", broken=False)
    result = runner.invoke(
        app,
        ["grade", "--spec", "staging_ingest", "--artifacts", str(tmp_path / "dev")],
    )
    assert result.exit_code == 0, result.stdout
    assert "staging_ingest:" in result.stdout
    assert "passed" in result.stdout
    assert "failed" in result.stdout
