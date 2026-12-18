"""Shared test setup."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_pass_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the live pass cache and live results files out of the repo during tests."""
    monkeypatch.setenv("FLOWSMITH_CACHE_DIR", str(tmp_path / "pass-cache"))
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setenv("FLOWSMITH_RESULTS_DIR", str(results))


@pytest.fixture(autouse=True)
def _no_real_claude_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never spawn the real claude CLI; inject a runner instead."""

    def refuse(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("a test tried to run the real claude CLI")

    monkeypatch.setattr("flowsmith.providers._run_claude_cli", refuse)
