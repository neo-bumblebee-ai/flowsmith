"""Parallel spec runs keep separate workspaces and prefix each line."""

from __future__ import annotations

import asyncio
from pathlib import Path

from flowsmith.evals import format_run_table, load_spec, promote_graded_pass, run_sequence
from flowsmith.live import live_policy, module_ownership, seed_missing_dependencies
from flowsmith.models import SpecReport
from flowsmith.plan_gate import locked_interface_text
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider


def test_two_specs_run_side_by_side_with_prefixed_lines(tmp_path: Path, capsys) -> None:
    root = find_repo_root()
    specs = [
        root / "specs" / "01_staging_ingest.md",
        root / "specs" / "02_conformed_dimensions.md",
    ]
    reports, _pr = asyncio.run(
        run_sequence(
            specs,
            target=root / "examples" / "northwind",
            out_dir=tmp_path / "out",
            policy=load_policy(root / "guardrails.yaml"),
            policy_path=root / "guardrails.yaml",
            provider=MockProvider(root),
            skills_dir=root / "skills",
            lessons_seed=root / "skills" / "lessons.md",
            project_root=root,
            approve=False,
            open_pr=False,
            jobs=2,
        )
    )
    printed = capsys.readouterr().out
    assert {report.id for report in reports} == {"staging_ingest", "conformed_dimensions"}
    assert all(report.passed for report in reports)
    assert "[staging_ingest] " in printed
    assert "[conformed_dimensions] " in printed
    assert (tmp_path / "out" / "staging_ingest" / "workspace").is_dir()
    assert (tmp_path / "out" / "conformed_dimensions" / "workspace").is_dir()
    table = format_run_table(reports)
    assert "staging_ingest | pass |" in table
    assert "wall_s" in table


def test_run_table_includes_a_grade_when_one_was_recorded() -> None:
    report = SpecReport(
        id="staging_ingest",
        title="stage",
        passed=True,
        iterations=1,
        steps=4,
        cost_usd=0.012,
        tokens=10,
        wall_time_s=3.5,
        stop_reason="approved",
        tests_passed=True,
        review_approved=True,
        trace_path="trace.jsonl",
        pr_status="pending",
        grade_summary="8 passed, 0 failed",
    )
    table = format_run_table([report])
    assert "grade" in table.splitlines()[0]
    assert "stop_reason" in table.splitlines()[0]
    assert "8 passed, 0 failed" in table


def test_clean_hidden_grade_overrides_a_later_no_go() -> None:
    report = SpecReport(
        id="conformed_dimensions",
        title="dims",
        passed=False,
        iterations=1,
        steps=4,
        cost_usd=0.02,
        tokens=10,
        wall_time_s=30.0,
        stop_reason="no-go",
        tests_passed=True,
        review_approved=False,
        trace_path="trace.jsonl",
        pr_status="pending",
        grade_summary="2 passed, 0 failed",
    )
    promote_graded_pass(report)
    assert report.passed
    assert "no-go" in report.stop_reason
    empty = report.model_copy(update={"grade_summary": "0 passed, 0 failed", "passed": False, "stop_reason": "error"})
    promote_graded_pass(empty)
    assert not empty.passed


def test_prior_modules_are_seeded_and_named_read_only(tmp_path: Path) -> None:
    root = find_repo_root()
    reference = root / "examples" / "northwind"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    copied = seed_missing_dependencies(
        workspace,
        reference,
        "conformed_dimensions",
        {"staging_ingest"},
        force=True,
        overwrite=True,
    )
    assert (workspace / "warehouse" / "sqlutil.py").is_file()
    assert (workspace / "warehouse" / "staging.py").is_file()
    assert "warehouse/sqlutil.py" in copied
    prior, creates = module_ownership("conformed_dimensions")
    assert "warehouse/staging.py" in prior
    assert "warehouse/dims.py" in creates
    assert "warehouse/sqlutil.py" not in creates
    text = locked_interface_text(load_spec(root / "specs" / "02_conformed_dimensions.md"))
    assert "Files already in the workspace (read-only)" in text
    assert "warehouse/staging.py" in text
    assert "Files this spec creates" in text
    assert "warehouse/dims.py" in text
    staging = locked_interface_text(load_spec(root / "specs" / "01_staging_ingest.md"))
    assert "warehouse/sqlutil.py" in staging.split("Files this spec creates", 1)[1]
    policy = live_policy(load_policy(root / "guardrails.yaml"), max_tokens=None, max_cost_usd=None)
    assert policy.max_iterations == 8
