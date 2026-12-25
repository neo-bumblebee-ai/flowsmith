"""The command line starts and explains itself."""

from __future__ import annotations

from typer.testing import CliRunner

from flowsmith.cli import app

runner = CliRunner()


def test_help_describes_a_data_engineering_harness() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    text = result.stdout
    assert "FlowSmith" in text
    assert "data-engineering" in text
    assert "fs" in text
    assert "software factory" not in text.lower()


def test_eval_help() -> None:
    result = runner.invoke(app, ["eval", "--help"])
    assert result.exit_code == 0
    assert "mock" in result.stdout
