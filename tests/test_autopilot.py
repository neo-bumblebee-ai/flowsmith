"""Autopilot policy: soft loops, hard alerts, ceilings, resume, and stuck detection."""

from __future__ import annotations

import json
from pathlib import Path

from flowsmith.autopilot import AutopilotPolicy, StageResult, load_autopilot_policy, run_autopilot
from flowsmith.policy import find_repo_root, load_policy

STAGES = ["riya", "ava", "plan", "contract", "dev", "tess", "dex", "leo"]


class Ok:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def run(self, spec_id: str, stage: str, feedback: str) -> StageResult:
        del spec_id, feedback
        self.calls.append(stage)
        return StageResult(ok=True, output="ok", tokens=4, cost_usd=0.01, provider="fake")


def test_policy_loads_from_toml() -> None:
    policy = load_autopilot_policy(find_repo_root() / "flowsmith.toml")
    assert policy.max_iterations_per_stage == 3
    assert policy.max_iterations_per_spec == 12
    assert policy.max_cost_usd_per_run == 2.0
    assert policy.max_cost_usd_per_spec == 1.0
    assert policy.max_tokens == 200000
    assert policy.timeout_s == 3600
    assert policy.max_identical_failures == 2
    assert policy.plan_max_rounds == 3


def test_happy_path_chains_every_stage(tmp_path: Path) -> None:
    runner = Ok()
    code, summary = run_autopilot(["staging_ingest"], runner, AutopilotPolicy(), tmp_path)
    assert code == 0
    assert runner.calls == STAGES
    assert "staging_ingest | pass" in summary
    assert "fake=$0.0800" in summary
    assert "completed" in summary
    checkpoint = json.loads((tmp_path / "checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["specs"]["staging_ingest"]["completed_stages"] == STAGES
    assert not (tmp_path / "ALERT.md").exists()
    assert not (tmp_path / "pr.md").exists()


def test_soft_failure_loops_back_to_dev(tmp_path: Path) -> None:
    calls: list[str] = []
    tess = {"n": 0}

    def run(spec_id: str, stage: str, feedback: str) -> StageResult:
        del spec_id, feedback
        calls.append(stage)
        if stage == "tess":
            tess["n"] += 1
            if tess["n"] == 1:
                return StageResult(
                    ok=False,
                    soft=True,
                    kind="tess",
                    back_to="dev",
                    feedback="fix the join",
                    output="fix the join",
                )
        return StageResult(ok=True, output="ok", provider="fake")

    code, summary = run_autopilot(["staging_ingest"], run, AutopilotPolicy(), tmp_path)
    assert code == 0
    assert calls.count("dev") == 2
    assert calls.count("tess") == 2
    assert "dev=2" in summary
    assert "pass" in summary


def test_hard_failure_pauses_and_writes_alert(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def run(spec_id: str, stage: str, feedback: str) -> StageResult:
        del feedback
        calls.append((spec_id, stage))
        if stage == "tess":
            return StageResult(
                ok=False,
                soft=True,
                kind="tests",
                back_to="dev",
                feedback="hidden tests failed",
                output="AssertionError: hidden tests failed",
            )
        return StageResult(ok=True, output="ok")

    policy = AutopilotPolicy(max_iterations_per_stage=2)
    code, summary = run_autopilot(["staging_ingest", "data_quality"], run, policy, tmp_path)
    assert code == 1
    assert all(spec == "staging_ingest" for spec, _stage in calls)
    alert = (tmp_path / "ALERT.md").read_text(encoding="utf-8")
    assert "hidden tests still failing after the stage cap" in alert
    assert "AssertionError: hidden tests failed" in alert
    assert "Next suggested action" in alert
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "paused"
    assert status["reason"] == "hidden tests still failing after the stage cap"
    assert "data_quality | not started" in summary


def test_cost_ceiling_stops_the_run(tmp_path: Path) -> None:
    calls: list[str] = []

    def run(spec_id: str, stage: str, feedback: str) -> StageResult:
        del spec_id, feedback
        calls.append(stage)
        return StageResult(ok=True, output="ok", tokens=10, cost_usd=5, provider="fake")

    policy = AutopilotPolicy(max_cost_usd_per_run=1, max_cost_usd_per_spec=1)
    code, summary = run_autopilot(["staging_ingest", "data_quality"], run, policy, tmp_path)
    assert code == 1
    assert calls == ["riya"]
    assert "cost ceiling" in (tmp_path / "ALERT.md").read_text(encoding="utf-8")
    assert "data_quality | not started" in summary


def test_resume_skips_completed_stages(tmp_path: Path) -> None:
    payload = {
        "specs": {
            "staging_ingest": {
                "status": "running",
                "completed_stages": ["riya", "ava"],
                "iterations": {"riya": 1, "ava": 1},
                "tokens_by_provider": {"fake": 8},
                "cost_by_provider": {"fake": 0.02},
                "stop_reason": "",
            }
        }
    }
    (tmp_path / "checkpoint.json").write_text(json.dumps(payload), encoding="utf-8")
    calls: list[str] = []

    def run(spec_id: str, stage: str, feedback: str) -> StageResult:
        del spec_id, feedback
        calls.append(stage)
        return StageResult(ok=True, output="ok", tokens=1, cost_usd=0, provider="fake")

    code, _summary = run_autopilot(["staging_ingest"], run, AutopilotPolicy(), tmp_path, resume=True)
    assert code == 0
    assert calls == ["plan", "contract", "dev", "tess", "dex", "leo"]
    assert "riya" not in calls
    assert "ava" not in calls


def test_timeout_pauses_before_a_call(tmp_path: Path) -> None:
    runner = Ok()
    code, _summary = run_autopilot(["staging_ingest"], runner, AutopilotPolicy(timeout_s=0), tmp_path)
    assert code == 1
    assert runner.calls == []
    assert "timeout" in (tmp_path / "ALERT.md").read_text(encoding="utf-8")


def test_mock_provider_chains_one_spec(tmp_path: Path) -> None:
    from flowsmith.autopilot import ProviderStageRunner
    from flowsmith.evals import load_spec
    from flowsmith.providers import MockProvider
    from flowsmith.role_config import ROLES

    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    mock = MockProvider(root)
    runner = ProviderStageRunner(
        {name: mock for name in ROLES},
        {spec.id: spec},
        load_policy(root / "guardrails.yaml"),
        root / "skills",
        workspace=tmp_path / "workspace",
    )
    code, summary = run_autopilot([spec.id], runner, AutopilotPolicy(), tmp_path / "run")
    assert code == 0, summary
    assert "staging_ingest | pass" in summary


def test_stuck_detection(tmp_path: Path) -> None:
    calls: list[str] = []

    def run(spec_id: str, stage: str, feedback: str) -> StageResult:
        del spec_id, feedback
        calls.append(stage)
        if stage == "dev":
            return StageResult(
                ok=False,
                soft=True,
                kind="json",
                back_to="dev",
                feedback="same parse error",
                output="same parse error",
            )
        return StageResult(ok=True, output="ok")

    policy = AutopilotPolicy(max_identical_failures=2, max_iterations_per_stage=5)
    code, _summary = run_autopilot(["staging_ingest"], run, policy, tmp_path)
    assert code == 1
    assert calls.count("dev") == 2
    alert = (tmp_path / "ALERT.md").read_text(encoding="utf-8")
    assert "stuck loop" in alert
    assert "same parse error" in alert
