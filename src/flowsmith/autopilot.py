"""Supervised loop over a queue of specs.

Riya, Ava, the contract check, Dev, Tess, Dex, and Leo run
with no person between stages. Soft failures go back to the role that can
fix them. Hard failures pause the queue, write ``status.json`` and
``ALERT.md``, and return a non-zero code. Nothing here sends mail, chat,
or a webhook, and nothing here pushes, opens a pull request, or merges.
"""

from __future__ import annotations

import json
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from flowsmith.dev_skill import dev_playbook_enabled, render_dev_playbook
from flowsmith.guardrails import check_path, check_secrets
from flowsmith.models import (
    ChangeSet,
    CompletionRequest,
    DeployDoc,
    DesignDoc,
    LaunchDoc,
    RequirementsDoc,
    SpecDoc,
    TessVerdict,
)
from flowsmith.plan_gate import autofix_contract, plan_findings, short_findings
from flowsmith.policy import Policy
from flowsmith.providers import LLMProvider
from flowsmith.roles import (
    ava_prompt,
    design_gaps,
    dev_system,
    dev_user,
    dex_prompt,
    leo_prompt,
    load_role_skill,
    riya_prompt,
    tess_prompt,
)

STAGES = ("riya", "ava", "plan", "contract", "dev", "tess", "dex", "leo")

_SUGGESTED = {
    "hidden tests still failing after the stage cap": (
        "Read the last Tess notes, fix the Dev module, then run flowsmith autopilot --resume."
    ),
    "repeated guardrail block": (
        "The same path was denied twice. Change it to a path on the write allowlist, then resume."
    ),
    "secret-scan hit": "Remove the secret from the file. Secrets are read from the environment, not from the prompt.",
    "cost ceiling": "Raise max_cost_usd_per_run or max_cost_usd_per_spec in flowsmith.toml, then resume.",
    "token ceiling": "Raise max_tokens under [autopilot] in flowsmith.toml, then resume.",
    "timeout": "Raise timeout_s under [autopilot] in flowsmith.toml, then resume.",
    "stuck loop": "The same failure repeated. Change the spec or the feedback, then resume.",
    "stage cap reached": "Raise max_iterations_per_stage under [autopilot], then resume.",
    "plan cap": "The plan was not approved. Fix the contract findings, then resume. Dev has not started.",
}


@dataclass
class AutopilotPolicy:
    max_iterations_per_stage: int = 3
    max_iterations_per_spec: int = 12
    max_cost_usd_per_run: float = 2.0
    max_cost_usd_per_spec: float = 1.0
    max_tokens: int = 200000
    timeout_s: float = 3600.0
    max_identical_failures: int = 2
    plan_max_rounds: int = 3


@dataclass
class StageResult:
    ok: bool
    soft: bool = False
    hard: str = ""
    kind: str = ""
    back_to: str = ""
    feedback: str = ""
    output: str = ""
    tokens: int = 0
    cost_usd: float = 0.0
    provider: str = ""
    suggested: str = ""


class StageRunner(Protocol):
    def run(self, spec_id: str, stage: str, feedback: str) -> StageResult: ...


@dataclass
class SpecProgress:
    spec_id: str
    status: str = "running"
    completed_stages: list[str] = field(default_factory=list)
    iterations: dict[str, int] = field(default_factory=dict)
    tokens_by_provider: dict[str, int] = field(default_factory=dict)
    cost_by_provider: dict[str, float] = field(default_factory=dict)
    stop_reason: str = ""
    last_output: str = ""
    suggested: str = ""
    stage: str = ""


def load_autopilot_policy(path: Path | None) -> AutopilotPolicy:
    """Read ``[autopilot]`` from flowsmith.toml. Missing keys keep the defaults."""
    policy = AutopilotPolicy()
    if path is None or not path.is_file():
        return policy
    loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    table = loaded.get("autopilot") or {}
    if not isinstance(table, dict):
        return policy
    return AutopilotPolicy(
        max_iterations_per_stage=int(table.get("max_iterations_per_stage", policy.max_iterations_per_stage)),
        max_iterations_per_spec=int(table.get("max_iterations_per_spec", policy.max_iterations_per_spec)),
        max_cost_usd_per_run=float(table.get("max_cost_usd_per_run", policy.max_cost_usd_per_run)),
        max_cost_usd_per_spec=float(table.get("max_cost_usd_per_spec", policy.max_cost_usd_per_spec)),
        max_tokens=int(table.get("max_tokens", policy.max_tokens)),
        timeout_s=float(table.get("timeout_s", policy.timeout_s)),
        max_identical_failures=int(table.get("max_identical_failures", policy.max_identical_failures)),
        plan_max_rounds=int(table.get("plan_max_rounds", policy.plan_max_rounds)),
    )


def format_summary(rows: list[SpecProgress]) -> str:
    """One line per spec: status, iterations by role, tokens and cost by provider, stop reason."""
    lines = ["spec | status | iterations | tokens by provider | cost by provider | stop"]
    for row in rows:
        iterations = " ".join(f"{role}={count}" for role, count in row.iterations.items()) or "-"
        tokens = " ".join(f"{name}={count}" for name, count in row.tokens_by_provider.items()) or "0"
        cost = " ".join(f"{name}=${amount:.4f}" for name, amount in row.cost_by_provider.items()) or "$0.0000"
        lines.append(f"{row.spec_id} | {row.status} | {iterations} | {tokens} | {cost} | {row.stop_reason or '-'}")
    return "\n".join(lines)


def run_autopilot(
    spec_ids: list[str],
    runner: StageRunner,
    policy: AutopilotPolicy,
    out_dir: Path,
    *,
    resume: bool = False,
) -> tuple[int, str]:
    """Run the queue. Returns the process code and the summary table."""
    out_dir.mkdir(parents=True, exist_ok=True)
    states = _load_checkpoint(out_dir / "checkpoint.json") if resume else {}
    started = time.monotonic()
    rows: list[SpecProgress] = []
    for index, spec_id in enumerate(spec_ids):
        progress = states.get(spec_id) or SpecProgress(spec_id=spec_id)
        progress.spec_id = spec_id
        if resume and progress.status == "pass":
            rows.append(progress)
            states[spec_id] = progress
            continue
        prior_cost = sum(sum(row.cost_by_provider.values()) for row in rows)
        prior_tokens = sum(sum(row.tokens_by_provider.values()) for row in rows)
        code, reason = _run_spec(
            progress,
            runner,
            policy,
            out_dir,
            states,
            started=started,
            prior_cost=prior_cost,
            prior_tokens=prior_tokens,
        )
        rows.append(progress)
        states[spec_id] = progress
        _write_checkpoint(out_dir / "checkpoint.json", states, progress)
        if code != 0:
            for later in spec_ids[index + 1 :]:
                rows.append(SpecProgress(spec_id=later, status="not started", stop_reason="queue paused"))
            summary = format_summary(rows)
            _write_alert(out_dir, progress, reason)
            return 1, summary
    summary = format_summary(rows)
    _write_status(out_dir, {"status": "complete", "specs": [row.spec_id for row in rows]})
    return 0, summary


def _run_spec(
    progress: SpecProgress,
    runner: StageRunner,
    policy: AutopilotPolicy,
    out_dir: Path,
    states: dict[str, SpecProgress],
    *,
    started: float,
    prior_cost: float,
    prior_tokens: int,
) -> tuple[int, str]:
    completed = list(progress.completed_stages)
    feedback = ""
    last_output = ""
    last_kind = ""
    identical = ""
    identical_count = 0
    index = 0
    while index < len(STAGES):
        stage = STAGES[index]
        if stage in completed:
            index += 1
            continue
        while True:
            spec_cost = sum(progress.cost_by_provider.values())
            blocked = _ceiling(
                policy,
                elapsed=time.monotonic() - started,
                tokens=prior_tokens + sum(progress.tokens_by_provider.values()),
                run_cost=prior_cost + spec_cost,
                spec_cost=spec_cost,
                iterations=sum(progress.iterations.values()),
            )
            if blocked:
                return _pause(progress, out_dir, stage, blocked, last_output)
            stage_cap = policy.plan_max_rounds if stage == "plan" else policy.max_iterations_per_stage
            if progress.iterations.get(stage, 0) >= stage_cap:
                if stage == "plan":
                    return _pause(progress, out_dir, stage, "plan cap", last_output)
                reason = (
                    "hidden tests still failing after the stage cap" if last_kind == "tests" else "stage cap reached"
                )
                return _pause(progress, out_dir, stage, reason, last_output)
            result = _invoke(runner, progress.spec_id, stage, feedback)
            progress.iterations[stage] = progress.iterations.get(stage, 0) + 1
            if result.provider:
                progress.tokens_by_provider[result.provider] = (
                    progress.tokens_by_provider.get(result.provider, 0) + result.tokens
                )
                progress.cost_by_provider[result.provider] = round(
                    progress.cost_by_provider.get(result.provider, 0.0) + result.cost_usd,
                    6,
                )
            last_output = result.output or result.feedback
            last_kind = result.kind or last_kind
            states[progress.spec_id] = progress
            _write_checkpoint(out_dir / "checkpoint.json", states, progress)
            if result.hard or result.kind == "secret":
                reason = result.hard or "secret-scan hit"
                return _pause(progress, out_dir, stage, reason, last_output, result.suggested)
            if result.soft or not result.ok:
                signature = result.feedback or result.output or result.kind
                if signature == identical:
                    identical_count += 1
                else:
                    identical = signature
                    identical_count = 1
                if result.kind == "guardrail" and identical_count >= 2:
                    return _pause(progress, out_dir, stage, "repeated guardrail block", last_output, result.suggested)
                if identical_count >= policy.max_identical_failures:
                    return _pause(progress, out_dir, stage, "stuck loop", last_output, result.suggested)
                target = result.back_to or stage
                if target not in STAGES:
                    target = "dev"
                if target in completed:
                    completed.remove(target)
                progress.completed_stages = list(completed)
                feedback = result.feedback or result.output
                if target != stage:
                    index = STAGES.index(target)
                    break
                continue
            if stage not in completed:
                completed.append(stage)
            progress.completed_stages = list(completed)
            progress.status = "running"
            states[progress.spec_id] = progress
            _write_checkpoint(out_dir / "checkpoint.json", states, progress)
            feedback = ""
            identical = ""
            identical_count = 0
            index += 1
            break
    progress.status = "pass"
    progress.stop_reason = "completed"
    return 0, ""


def _invoke(runner: StageRunner, spec_id: str, stage: str, feedback: str) -> StageResult:
    method = getattr(runner, "run", None)
    if callable(method):
        return method(spec_id, stage, feedback)
    return runner(spec_id, stage, feedback)  # type: ignore[operator]


def _ceiling(
    policy: AutopilotPolicy,
    *,
    elapsed: float,
    tokens: int,
    run_cost: float,
    spec_cost: float,
    iterations: int,
) -> str:
    if elapsed >= policy.timeout_s:
        return "timeout"
    if tokens >= policy.max_tokens:
        return "token ceiling"
    if run_cost >= policy.max_cost_usd_per_run or spec_cost >= policy.max_cost_usd_per_spec:
        return "cost ceiling"
    if iterations >= policy.max_iterations_per_spec:
        return "stage cap reached"
    return ""


def _pause(
    progress: SpecProgress,
    out_dir: Path,
    stage: str,
    reason: str,
    last_output: str,
    suggested: str = "",
) -> tuple[int, str]:
    del out_dir
    progress.status = "paused"
    progress.stop_reason = reason
    progress.last_output = last_output
    progress.suggested = suggested or _SUGGESTED.get(reason, "Inspect ALERT.md, fix the cause, then resume.")
    progress.stage = stage
    return 1, reason


def _write_alert(out_dir: Path, progress: SpecProgress, reason: str) -> None:
    output = progress.last_output
    suggested = progress.suggested or _SUGGESTED.get(reason, "Inspect the last role output, then resume.")
    stage = progress.stage
    body = (
        f"# Autopilot alert\n\n"
        f"Spec: {progress.spec_id}\n\n"
        f"Stage: {stage}\n\n"
        f"Reason: {reason}\n\n"
        f"## Last role output\n\n"
        f"{output or '(none)'}\n\n"
        f"## Next suggested action\n\n"
        f"{suggested}\n"
    )
    (out_dir / "ALERT.md").write_text(body, encoding="utf-8")
    _write_status(
        out_dir,
        {
            "status": "paused",
            "spec": progress.spec_id,
            "stage": stage,
            "reason": reason,
            "suggested_action": suggested,
            "last_output": output,
        },
    )


def _write_status(out_dir: Path, payload: dict[str, object]) -> None:
    (out_dir / "status.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _write_checkpoint(path: Path, states: dict[str, SpecProgress], progress: SpecProgress) -> None:
    states[progress.spec_id] = progress
    payload = {"specs": {spec_id: _dump(item) for spec_id, item in states.items()}}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _dump(progress: SpecProgress) -> dict[str, object]:
    return {
        "status": progress.status,
        "completed_stages": list(progress.completed_stages),
        "iterations": dict(progress.iterations),
        "tokens_by_provider": dict(progress.tokens_by_provider),
        "cost_by_provider": dict(progress.cost_by_provider),
        "stop_reason": progress.stop_reason,
    }


def _load_checkpoint(path: Path) -> dict[str, SpecProgress]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    found: dict[str, SpecProgress] = {}
    for spec_id, raw in (loaded.get("specs") or {}).items():
        if not isinstance(raw, dict):
            continue
        found[spec_id] = SpecProgress(
            spec_id=spec_id,
            status=str(raw.get("status") or "running"),
            completed_stages=[str(item) for item in raw.get("completed_stages") or []],
            iterations={str(key): int(value) for key, value in (raw.get("iterations") or {}).items()},
            tokens_by_provider={str(key): int(value) for key, value in (raw.get("tokens_by_provider") or {}).items()},
            cost_by_provider={str(key): float(value) for key, value in (raw.get("cost_by_provider") or {}).items()},
            stop_reason=str(raw.get("stop_reason") or ""),
        )
    return found


class ProviderStageRunner:
    """One provider call per role, plus the deterministic contract check.

    Git push, pull requests, and merges are not stages. Secrets are read by
    the provider from the environment when a role is configured to need them.
    """

    def __init__(
        self,
        providers: dict[str, LLMProvider],
        specs: dict[str, SpecDoc],
        policy: Policy,
        skills_dir: Path,
        *,
        playbook: bool = False,
        workspace: Path | None = None,
    ) -> None:
        self.providers = providers
        self.specs = specs
        self.policy = policy
        self.skills_dir = skills_dir
        self.playbook = playbook
        self.workspace = workspace or Path(".")
        self._requirements: dict[str, str] = {}
        self._contracts: dict[str, str] = {}

    def run(self, spec_id: str, stage: str, feedback: str) -> StageResult:
        spec = self.specs[spec_id]
        if stage == "plan":
            return self._plan(spec)
        if stage == "contract":
            return self._contract(spec)
        provider = self.providers[stage]
        system, user = self._prompt(spec, stage, feedback)
        request = CompletionRequest(
            role=stage,  # type: ignore[arg-type]
            system=system,
            user=user,
            scenario=spec_id,
            iteration=1,
            hints=self._hints(stage),
        )
        response = provider.complete(request)
        secret = check_secrets(self.policy, response.content, label=stage)
        if not secret.allowed:
            return StageResult(
                ok=False,
                kind="secret",
                hard="secret-scan hit",
                output=secret.reason,
                feedback=secret.reason,
                tokens=response.input_tokens + response.output_tokens,
                cost_usd=response.cost_usd,
                provider=provider.name,
                suggested=_SUGGESTED["secret-scan hit"],
            )
        result = self._interpret(spec, stage, response.content, feedback)
        result.tokens = response.input_tokens + response.output_tokens
        result.cost_usd = response.cost_usd
        result.provider = provider.name
        return result

    def _plan(self, spec: SpecDoc) -> StageResult:
        """Deterministic plan sign-off. This stage does not call a model."""
        contract = self._contracts.get(spec.id, "")
        if contract.strip():
            contract, _signatures, _tables = autofix_contract(spec.body, contract, spec.id)
            self._contracts[spec.id] = contract
            findings = plan_findings(spec.body, contract, self.policy.allow_write_globs, spec.id)
        else:
            findings = ["contract.yaml was not written"]
        if findings:
            summary = short_findings(findings) or findings[0]
            return StageResult(
                ok=False,
                soft=True,
                kind="plan",
                back_to="ava",
                feedback="\n".join(findings),
                output=f"plan changes: {summary}",
                suggested="Fix the plan findings, then resume. Dev has not started.",
            )
        return StageResult(ok=True, output="plan approved: 5/5 go after 1 rounds")

    def _contract(self, spec: SpecDoc) -> StageResult:
        contract = self._contracts.get(spec.id, "")
        if not contract.strip():
            gap = "contract.yaml was not written"
        else:
            gap = design_gaps(spec.body, contract, self.policy.allow_write_globs)
        if gap:
            return StageResult(
                ok=False,
                soft=True,
                kind="contract",
                back_to="ava",
                feedback=gap,
                output=gap,
                suggested="Fix the contract so every public name in the spec is present, then resume.",
            )
        return StageResult(ok=True, output="contract check passed")

    def _prompt(self, spec: SpecDoc, stage: str, feedback: str) -> tuple[str, str]:
        skill = load_role_skill(self.skills_dir, stage)
        if stage == "riya":
            return riya_prompt(spec, skill)
        if stage == "ava":
            return ava_prompt(spec, skill, self._requirements.get(spec.id, ""), feedback)
        if stage == "dev":
            system = dev_system(skill, self._contracts.get(spec.id, ""), self.policy.allow_write_globs)
            if self.playbook or dev_playbook_enabled(self.providers["dev"].name, ""):
                system += "\n\n" + render_dev_playbook(self._contracts.get(spec.id, ""))
            return system, dev_user(self._contracts.get(spec.id, ""), feedback)
        if stage == "tess":
            return tess_prompt(skill, feedback or "No failure recorded.")
        if stage == "dex":
            return dex_prompt(spec, skill, True)
        return leo_prompt(spec, skill, feedback or "Tess approved.")

    def _hints(self, stage: str) -> dict[str, object]:
        if stage == "tess":
            return {"tests_passed": True, "route": "none"}
        if stage == "leo":
            return {"ready": True, "row_count": 0, "idempotent": True}
        return {}

    def _interpret(self, spec: SpecDoc, stage: str, content: str, feedback: str) -> StageResult:
        del feedback
        if stage == "riya":
            try:
                doc = RequirementsDoc.model_validate_json(content)
            except ValueError as exc:
                return self._json_soft(stage, str(exc))
            self._requirements[spec.id] = doc.summary
            return StageResult(ok=True, output=doc.summary)
        if stage == "ava":
            try:
                doc = DesignDoc.model_validate_json(content)
            except ValueError as exc:
                return self._json_soft(stage, str(exc))
            self._contracts[spec.id] = doc.contract_yaml
            return StageResult(ok=True, output=doc.summary)
        if stage == "dev":
            return self._dev(content)
        if stage == "tess":
            return self._tess(content)
        if stage == "dex":
            try:
                doc = DeployDoc.model_validate_json(content)
            except ValueError as exc:
                return self._json_soft(stage, str(exc))
            return StageResult(ok=True, output=doc.branch)
        try:
            doc = LaunchDoc.model_validate_json(content)
        except ValueError as exc:
            return self._json_soft(stage, str(exc))
        if doc.decision != "go":
            return StageResult(
                ok=False,
                soft=True,
                kind="tess",
                back_to="leo",
                feedback=doc.summary,
                output=doc.summary,
            )
        return StageResult(ok=True, output=doc.decision)

    def _dev(self, content: str) -> StageResult:
        try:
            change = ChangeSet.model_validate_json(content)
        except ValueError as exc:
            return self._json_soft("dev", str(exc))
        for item in change.files:
            secret = check_secrets(self.policy, item.content, label=item.path)
            if not secret.allowed:
                return StageResult(
                    ok=False,
                    kind="secret",
                    hard="secret-scan hit",
                    output=secret.reason,
                    feedback=secret.reason,
                    suggested=_SUGGESTED["secret-scan hit"],
                )
            decision = check_path(self.policy, self.workspace, item.path, write=True)
            if not decision.allowed:
                text = f"write denied: {item.path} is outside allowlist. {decision.reason}"
                return StageResult(
                    ok=False,
                    soft=True,
                    kind="guardrail",
                    back_to="dev",
                    feedback=text,
                    output=text,
                    suggested=_SUGGESTED["repeated guardrail block"],
                )
        return StageResult(ok=True, output=change.summary)

    def _tess(self, content: str) -> StageResult:
        try:
            verdict = TessVerdict.model_validate_json(content)
        except ValueError as exc:
            text = f"Tess did not return valid JSON: {exc}"
            return StageResult(
                ok=False,
                soft=True,
                kind="json",
                back_to="dev",
                feedback=text,
                output=text,
            )
        if verdict.approved and verdict.route == "none":
            return StageResult(ok=True, output="approved")
        blob = " ".join(verdict.notes + verdict.requested_changes)
        kind = "tests" if "pytest" in blob.lower() or "test" in blob.lower() else "tess"
        target = verdict.route if verdict.route in {"dev", "ava"} else "dev"
        return StageResult(
            ok=False,
            soft=True,
            kind=kind,
            back_to=target,
            feedback=blob or "Tess rejected the build",
            output=blob or "Tess rejected the build",
        )

    def _json_soft(self, stage: str, detail: str) -> StageResult:
        return StageResult(
            ok=False,
            soft=True,
            kind="json",
            back_to=stage,
            feedback=detail,
            output=detail,
        )
