"""Waves: specs that do not need each other run side by side on one warehouse, on the mock provider."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from flowsmith.catalog import SCENARIOS
from flowsmith.evals import HANDOFF_FILES, _mark_clashes, run_sequence
from flowsmith.models import SpecReport
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider
from flowsmith.schedule import plan_waves, spec_dependencies

ROOT = find_repo_root()
REFERENCE = ROOT / "examples" / "northwind"


def test_needs_cover_every_graph_link_and_point_to_earlier_specs() -> None:
    needs = spec_dependencies(REFERENCE)
    assert set(needs) == set(SCENARIOS)
    graph = json.loads((ROOT / "docs" / "graph.json").read_text(encoding="utf-8"))
    for edge in graph["edges"]:
        if edge["kind"] == "depends_on":
            assert edge["to"].removeprefix("spec:") in needs[edge["from"].removeprefix("spec:")]
    order = list(SCENARIOS)
    for spec_id, wanted in needs.items():
        assert spec_id not in wanted
        assert all(order.index(dep) < order.index(spec_id) for dep in wanted), spec_id
    # Tests import more than modules do: data_quality's tests use the credit snapshots.
    assert "credit_and_snapshots" in needs["data_quality"]


def test_all_fifteen_specs_fit_in_eight_waves() -> None:
    waves = plan_waves(list(SCENARIOS), spec_dependencies(REFERENCE))
    assert waves == [
        ["staging_ingest"],
        ["conformed_dimensions", "schema_drift", "cdc_dedupe", "loss_triangle"],
        ["facts_and_late_arrivals", "scd2_merge", "scd2_backdated"],
        ["credit_and_snapshots", "earned_premium"],
        ["data_quality"],
        ["operate_and_correct", "streaming_serving"],
        ["daily_load"],
        ["reporting"],
    ]


def test_needs_outside_the_plan_are_ignored_and_cycles_are_refused() -> None:
    needs = {"a": set(), "b": {"a"}, "c": {"a"}, "d": {"b", "c"}}
    assert plan_waves(["a", "b", "c", "d"], needs) == [["a"], ["b", "c"], ["d"]]
    assert plan_waves(["d", "c"], needs) == [["c"], ["d"]]
    with pytest.raises(ValueError, match="cycle"):
        plan_waves(["x", "y"], {"x": {"y"}, "y": {"x"}})


def _report(spec_id: str) -> SpecReport:
    return SpecReport(
        id=spec_id,
        title=spec_id,
        passed=True,
        iterations=1,
        steps=1,
        cost_usd=0.0,
        tokens=0,
        wall_time_s=0.0,
        stop_reason="approved",
        tests_passed=True,
        review_approved=True,
        trace_path="trace.jsonl",
        pr_status="pending",
    )


def test_two_specs_that_change_one_file_differently_both_fail(tmp_path: Path) -> None:
    for spec_id, text in (("a", "one"), ("b", "two"), ("c", "one")):
        own = tmp_path / spec_id / "workspace"
        own.mkdir(parents=True)
        (own / "shared.py").write_text(text, encoding="utf-8")
        (own / "requirements.md").write_text(spec_id, encoding="utf-8")
    packed = [(_report(spec_id), [], ["shared.py", "requirements.md"]) for spec_id in ("a", "c")]
    _mark_clashes(["a", "c"], packed, tmp_path)
    assert all(report.passed for report, _d, _c in packed), "same bytes and handoff notes are not a clash"
    packed = [(_report(spec_id), [], ["shared.py"]) for spec_id in ("a", "b")]
    _mark_clashes(["a", "b"], packed, tmp_path)
    assert [report.passed for report, _d, _c in packed] == [False, False]
    assert packed[0][0].stop_reason == "conflict: shared.py also changed by b"
    assert packed[1][0].stop_reason == "conflict: shared.py also changed by a"


def _run(specs: list[str], out: Path, *, waves: bool) -> list[SpecReport]:
    paths = {path.stem.split("_", 1)[1]: path for path in sorted((ROOT / "specs").glob("*.md"))}
    reports, _pr = asyncio.run(
        run_sequence(
            [paths[spec_id] for spec_id in specs],
            target=REFERENCE,
            out_dir=out,
            policy=load_policy(ROOT / "guardrails.yaml"),
            policy_path=ROOT / "guardrails.yaml",
            provider=MockProvider(ROOT),
            skills_dir=ROOT / "skills",
            lessons_seed=ROOT / "skills" / "lessons.md",
            project_root=ROOT,
            approve=False,
            open_pr=False,
            jobs=4 if waves else 1,
            waves=waves,
        )
    )
    return reports


def _tracked(workspace: Path) -> dict[str, bytes]:
    """Every committed file but the handoff notes, by path."""
    out = subprocess.run(["git", "ls-files"], cwd=workspace, check=True, capture_output=True, text=True)
    return {
        relative: (workspace / relative).read_bytes()
        for relative in out.stdout.split()
        if relative not in HANDOFF_FILES
    }


def _added_by(workspace: Path, relative: str) -> str:
    out = subprocess.run(
        ["git", "log", "--format=%s", "--diff-filter=A", "--", relative],
        cwd=workspace,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def test_waves_match_the_plain_sequence(tmp_path: Path, capsys) -> None:
    # loss_triangle runs in wave 2, before earned_premium, and the harness seeds it a
    # reference copy of earned_premium's module and tests. Those must not reach the
    # shared workspace, or earned_premium would find its own answer on disk.
    specs = ["staging_ingest", "conformed_dimensions", "facts_and_late_arrivals", "earned_premium", "loss_triangle"]
    plain = _run(specs, tmp_path / "plain", waves=False)
    side = _run(specs, tmp_path / "waves", waves=True)
    printed = capsys.readouterr().out
    assert "wave 2/4: conformed_dimensions, loss_triangle" in printed
    assert "[loss_triangle] " in printed
    assert [report.id for report in side] == specs
    assert all(report.passed for report in side)
    for before, after in zip(plain, side, strict=True):
        assert (after.passed, after.iterations, after.steps) == (before.passed, before.iterations, before.steps)
    shared = tmp_path / "waves" / "workspace"
    assert _added_by(shared, "warehouse/earning.py") == "feat: earned_premium"
    assert _added_by(shared, "tests/test_earning.py") == "feat: earned_premium"
    # loss_triangle ran first, but earned_premium never sees it: the plain sequence would not.
    assert not (tmp_path / "waves" / "earned_premium" / "workspace" / "warehouse" / "triangle.py").exists()
    assert not (tmp_path / "waves" / "earned_premium" / "workspace" / "tests" / "test_triangle.py").exists()
    assert _tracked(shared) == _tracked(tmp_path / "plain" / "workspace")
    status = subprocess.run(["git", "status", "--porcelain"], cwd=shared, capture_output=True, text=True, check=True)
    assert status.stdout == ""


def test_a_failed_wave_stops_the_run(tmp_path: Path, monkeypatch) -> None:
    import flowsmith.evals as evals

    real = evals.run_spec

    async def failing(spec, **kwargs):
        report, decisions = await real(spec, **kwargs)
        if spec.id == "conformed_dimensions":
            report = report.model_copy(update={"passed": False, "stop_reason": "tests_failed"})
        return report, decisions

    monkeypatch.setattr(evals, "run_spec", failing)
    reports = _run(["staging_ingest", "conformed_dimensions", "schema_drift", "scd2_merge"], tmp_path, waves=True)
    assert [(report.id, report.passed) for report in reports] == [
        ("staging_ingest", True),
        ("conformed_dimensions", False),
        ("schema_drift", True),
    ]


def test_a_subset_commits_the_reference_modules_it_was_seeded(tmp_path: Path) -> None:
    # data_quality and reporting need specs outside this run. The plain sequence commits
    # the reference copies the harness seeds for them, so the branch imports; waves must too.
    specs = ["staging_ingest", "data_quality", "reporting"]
    plain = _run(specs, tmp_path / "plain", waves=False)
    side = _run(specs, tmp_path / "waves", waves=True)
    assert all(report.passed for report in plain + side)
    tracked = _tracked(tmp_path / "waves" / "workspace")
    assert "warehouse/dims.py" in tracked and "warehouse/daily.py" in tracked
    assert tracked == _tracked(tmp_path / "plain" / "workspace")
