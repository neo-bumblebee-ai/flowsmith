"""Choosing which specs an eval runs: `--only`, `--failed` and the latest results file."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from flowsmith.evals import failed_spec_ids, filter_spec_paths, latest_results_file, load_spec
from flowsmith.policy import find_repo_root


def _specs() -> list[Path]:
    root = find_repo_root() / "specs"
    return sorted(root.glob("*.md"))


def test_only_keeps_named_specs_in_directory_order() -> None:
    chosen = filter_spec_paths(
        _specs(),
        only="streaming_serving,credit_and_snapshots",
    )
    assert [load_spec(path).id for path in chosen] == ["credit_and_snapshots", "streaming_serving"]


def test_only_rejects_an_unknown_id() -> None:
    with pytest.raises(ValueError, match="unknown spec ids: nope"):
        filter_spec_paths(_specs(), only="nope,staging_ingest")


def test_failed_reads_the_newest_results_file(tmp_path: Path) -> None:
    older = tmp_path / "summary.json"
    older.write_text(
        json.dumps({"specs": [{"id": "staging_ingest", "passed": False}]}),
        encoding="utf-8",
    )
    newer = tmp_path / "later.json"
    newer.write_text(
        json.dumps(
            {
                "specs": [
                    {"id": "staging_ingest", "passed": True},
                    {"id": "credit_and_snapshots", "passed": False},
                    {"id": "data_quality", "passed": False},
                    {"id": "streaming_serving", "passed": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_700_000_100, 1_700_000_100))
    assert latest_results_file(tmp_path) == newer
    assert failed_spec_ids(tmp_path) == ["credit_and_snapshots", "data_quality"]
    chosen = filter_spec_paths(_specs(), failed=True, results_dir=tmp_path)
    assert [load_spec(path).id for path in chosen] == ["credit_and_snapshots", "data_quality"]


def test_failed_without_a_results_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="no eval results"):
        failed_spec_ids(tmp_path)
