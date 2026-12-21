"""Riya, Ava, Dev, Tess, Dex, and Leo, in that order.

Tess sends a failed contract check or a failed pytest run back to Dev.
A contract that drops a name from the spec goes back to Ava.
Dex writes the local deploy artifacts and does not push.
Leo opens a local DuckDB file, re-reads the source extract, and writes launch_report.md.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import shutil
import sys
import time
from pathlib import Path

import duckdb
import yaml

from flowsmith.catalog import SCENARIOS, Scenario
from flowsmith.dev_skill import contract_module_names, polish, render_dev_playbook, stub_errors
from flowsmith.edits import EDIT_INSTRUCTIONS, apply_edits, drop_cut_files
from flowsmith.guardrails import check_command, check_tests_required
from flowsmith.lessons import Lessons
from flowsmith.lint import autofix
from flowsmith.lint import check as ruff_check
from flowsmith.lint import summarize as ruff_summary
from flowsmith.loop import Budget, BudgetExceeded, ModelCall, _complete, _log, _tool, _write_one
from flowsmith.mcp_client import ToolError, WorkspaceClient, unwrap_error
from flowsmith.models import (
    ChangeSet,
    CompletionRequest,
    DeployDoc,
    DesignDoc,
    FileWrite,
    GuardrailDecision,
    LaunchDoc,
    PlanSignoff,
    PlanVerdict,
    RequirementsDoc,
    SpecDoc,
    SpecReport,
    TessVerdict,
)
from flowsmith.plan_gate import (
    autofix_contract,
    code_findings,
    contract_summary,
    dev_retry_detail,
    failure_signature,
    interface_rejection,
    item_covered_by_lock,
    item_grounded,
    item_out_of_scope,
    locked_interface_text,
    materialize_plan,
    plan_findings,
    pytest_feedback,
    review_checklist,
    reviewer_items,
    seeded_call_hint,
    short_findings,
    stop_signature,
)
from flowsmith.policy import Policy
from flowsmith.providers import LLMProvider
from flowsmith.roles import (
    PERSONAS,
    ava_prompt,
    contract_counts,
    contract_feedback,
    design_gaps,
    dev_system,
    dev_user,
    dex_prompt,
    feedback_route,
    format_write_denial,
    leo_prompt,
    load_role_skill,
    output_cap,
    paths_outside_contract,
    persona_line,
    plan_review_prompt,
    render_launch,
    render_requirements,
    riya_prompt,
    tess_action,
    tess_prompt,
)
from flowsmith.skills import Skill
from flowsmith.tracing import Tracer

DEFAULT_MAX_DEV_ATTEMPTS = 3


def _count(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def _artifact(out_dir: Path, relative: str, content: str) -> None:
    """Save a role's full output next to the trace. This is not a budgeted tool step."""
    path = out_dir / "artifacts" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if content.endswith("\n") else content + "\n", encoding="utf-8")


def _emit_contract_check(tracer: Tracer, feedback: str, iteration: int) -> None:
    """Deterministic Tess check. No model call and no token charge."""
    line = persona_line(
        "tess",
        "contract check failed, sent back to Ava",
        0,
        0.0,
        provider="deterministic",
        model="contract-check",
        seconds=0,
    )
    print(line)
    tracer.event(
        "role",
        "tess",
        ok=False,
        iteration=iteration,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        detail={"line": line, "action": "contract check", "feedback": feedback[:500]},
    )


def _ensure_listed_modules(
    workspace: Path,
    reference: Path,
    contract_text: str,
    build_paths: set[str],
) -> None:
    """Copy a dependency the contract names when this spec does not build it."""
    loaded = yaml.safe_load(contract_text) or {}
    if not isinstance(loaded, dict):
        return
    for module in loaded.get("modules") or []:
        if not isinstance(module, dict):
            continue
        relative = str(module.get("path") or "")
        if not relative or relative in build_paths:
            continue
        target = workspace / relative
        source = reference / relative
        if target.exists() or not source.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _pipeline_line(stop: str, role: str, detail: str) -> str:
    if stop == "approved":
        return "pipeline: complete end-to-end"
    why = detail.strip() or stop
    return f"pipeline: stopped at {role} ({why})"


def _emit(
    tracer: Tracer,
    call: ModelCall,
    role: str,
    action: str,
    *,
    ok: bool,
    iteration: int | None,
    inputs: list[str],
    outputs: list[str],
) -> str:
    tokens = call.input_tokens + call.output_tokens
    line = persona_line(
        role,
        action,
        tokens,
        call.cost_usd,
        provider=call.provider,
        model=call.model,
        seconds=getattr(call, "seconds", 0.0),
        cached=getattr(call, "cached_input_tokens", 0),
    )
    print(line)
    tracer.event(
        "role",
        role,
        ok=ok,
        iteration=iteration,
        tokens_in=call.input_tokens,
        tokens_out=call.output_tokens,
        cost_usd=call.cost_usd,
        detail={
            "line": line,
            "inputs": inputs,
            "outputs": outputs,
            "action": action,
            "provider": call.provider,
            "model": call.model,
        },
    )
    return line


def _ask_sync(
    provider: LLMProvider,
    tracer: Tracer,
    budget: Budget,
    *,
    role: str,
    system: str,
    user: str,
    scenario: str,
    iteration: int,
    model: type[RequirementsDoc]
    | type[DesignDoc]
    | type[ChangeSet]
    | type[TessVerdict]
    | type[DeployDoc]
    | type[LaunchDoc]
    | type[PlanVerdict],
    cap: int,
    hints: dict[str, object] | None = None,
) -> ModelCall:
    _note_role(role)
    return _complete(
        provider,
        tracer,
        budget,
        CompletionRequest(
            role=role,  # type: ignore[arg-type]
            system=system,
            user=user,
            scenario=scenario,
            iteration=iteration,
            hints=hints or {},
            max_output_tokens=cap,
            response_schema=model.model_json_schema(),
        ),
        model,
    )


async def _ask(
    provider: LLMProvider,
    tracer: Tracer,
    budget: Budget,
    *,
    role: str,
    system: str,
    user: str,
    scenario: str,
    iteration: int,
    model: type[RequirementsDoc]
    | type[DesignDoc]
    | type[ChangeSet]
    | type[TessVerdict]
    | type[DeployDoc]
    | type[LaunchDoc]
    | type[PlanVerdict],
    cap: int,
    hints: dict[str, object] | None = None,
) -> ModelCall:
    """Run the model call off the event loop. Dev shares a semaphore of 3."""
    _note_role(role)
    job = functools.partial(
        _ask_sync,
        provider,
        tracer,
        budget,
        role=role,
        system=system,
        user=user,
        scenario=scenario,
        iteration=iteration,
        model=model,
        cap=cap,
        hints=hints,
    )
    if role == "dev":
        async with _dev_slots():
            return await asyncio.to_thread(job)
    return await asyncio.to_thread(job)


async def _put(
    client: WorkspaceClient,
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    path: str,
    content: str,
    iteration: int,
    written: int,
) -> int:
    accepted, notes, written = await _write_one(
        client, tracer, budget, policy, workspace, path, content, iteration, written
    )
    if not accepted:
        raise RuntimeError("; ".join(notes) or f"failed to write {path}")
    return written


def _open_prod(path: Path) -> None:
    """Open the local prod database twice. The file is gitignored (``*.duckdb``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        connection = duckdb.connect(str(path))
        try:
            connection.execute("SELECT 1")
        finally:
            connection.close()


def _row_count(payload: str) -> int:
    data = json.loads(payload)
    rows = data.get("rows") or []
    if not rows or not rows[0]:
        return 0
    value = rows[0][0]
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def run_team(
    spec: SpecDoc,
    *,
    workspace: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills_dir: Path,
    lessons: Lessons,
    out_dir: Path,
    reference: Path,
    live: bool,
    max_output_tokens: int,
    role_providers: dict[str, LLMProvider] | None = None,
    dev_playbook: bool = False,
    max_dev_attempts: int = DEFAULT_MAX_DEV_ATTEMPTS,
    review: bool = False,
    show_tests: bool = False,
) -> tuple[SpecReport, list[GuardrailDecision]]:
    """Run one spec. Earlier specs may already have landed in ``workspace``.

    Dev gets at most ``max_dev_attempts`` attempts. The spec stops early with
    ``repeated_failure`` when two attempts in a row fail the same way.

    The reference tests are hidden from Dev unless ``show_tests`` is set. Dev then only learns
    about them from pytest's output when an attempt fails.
    """
    scenario: Scenario = SCENARIOS[spec.id]
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact_root = out_dir / "artifacts"
    if artifact_root.exists():
        shutil.rmtree(artifact_root)
    providers = role_providers or {name: provider for name in PERSONA_ORDER}
    tracer = Tracer(out_dir / "trace.jsonl", spec.id)
    budget = Budget(policy)
    budget.phase = "plan"
    from flowsmith.live import seed_missing_dependencies

    seed_missing_dependencies(workspace, reference, spec.id, set(), force=True, overwrite=True)
    decisions: list[GuardrailDecision] = []
    started_at = time.perf_counter()
    stop = "budget_iterations"
    stop_detail = ""
    stopped_role = "Riya"
    iterations = 0
    tests_passed = False
    review_approved = False
    dev_attempts = 0
    last_signature = ""
    skills = {role: load_role_skill(skills_dir, role) for role in PERSONA_ORDER}
    try:
        async with WorkspaceClient(workspace, policy_path) as client:
            stopped_role = "Riya"
            written, design = await _riya_and_ava(
                spec,
                scenario,
                skills,
                providers,
                tracer,
                budget,
                policy,
                workspace,
                client,
                max_output_tokens,
                out_dir,
            )
            stopped_role = "Ava"
            written, design, plan_ok = await _run_plan_gate(
                spec,
                skills,
                providers,
                tracer,
                budget,
                policy,
                workspace,
                client,
                max_output_tokens,
                out_dir,
                design,
                written,
                live,
            )
            budget.phase = "build"
            from flowsmith.live import describe_seeded_warehouse, module_ownership, seeded_module_source
            from flowsmith.policy import find_repo_root
            from flowsmith.skill_library import render_skills, select_library

            schema_text = describe_seeded_warehouse(workspace, spec.id)
            seeded_text = seeded_module_source(workspace, spec.id)
            tests_text = _visible_tests(reference, scenario) if show_tests else ""
            contract_text = design.contract_yaml
            library_skills = select_library(
                find_repo_root() / "skills" / "library",
                spec_id=spec.id,
                spec_text=spec.body,
                failure="",
            )
            library_text = render_skills(library_skills)
            prior_files, create_files = module_ownership(spec.id)
            dev_prefix = _dev_prefix(
                skills["dev"],
                contract_text,
                policy.allow_write_globs,
                dev_playbook,
                spec,
                prior_files=prior_files,
                create_files=create_files,
                seeded_text=seeded_text,
                tests_text=tests_text,
                library_text=library_text,
            )
            feedback = ""
            retry_ava = False
            failure = ""
            route = "dev"
            if not plan_ok:
                stop = "plan_iterations"
                stop_detail = "plan cap"
                stopped_role = "Ava"
            for iteration in range(1, policy.max_iterations + 1):
                if not plan_ok:
                    break
                iterations = iteration
                if retry_ava:
                    stopped_role = "Ava"
                    written, design = await _ava(
                        spec,
                        skills["ava"],
                        providers,
                        tracer,
                        budget,
                        policy,
                        workspace,
                        client,
                        max_output_tokens,
                        (workspace / "requirements.md").read_text(encoding="utf-8"),
                        written,
                        iteration,
                        out_dir,
                        feedback,
                    )
                    contract_text = design.contract_yaml
                    dev_prefix = _dev_prefix(
                        skills["dev"],
                        contract_text,
                        policy.allow_write_globs,
                        dev_playbook,
                        spec,
                        prior_files=prior_files,
                        create_files=create_files,
                        seeded_text=seeded_text,
                        tests_text=tests_text,
                        library_text=library_text,
                    )
                gap = design_gaps(spec.body, contract_text, policy.allow_write_globs)
                if gap:
                    feedback = contract_feedback(gap)
                    retry_ava = True
                    stopped_role = "Tess"
                    _emit_contract_check(tracer, feedback, iteration)
                    _artifact(out_dir, "tess-contract.txt", feedback)
                    lessons.append_failure(spec.id, iteration, feedback)
                    continue
                retry_ava = False
                _ensure_listed_modules(workspace, reference, contract_text, set(scenario.files))
                stopped_role = "Dev"
                written, failure, route, tests_passed, review_approved, signature = await _dev_and_tess(
                    spec,
                    scenario,
                    skills,
                    providers,
                    tracer,
                    budget,
                    policy,
                    policy_path,
                    workspace,
                    client,
                    reference,
                    decisions,
                    lessons,
                    max_output_tokens,
                    dev_prefix,
                    contract_text,
                    design.design_md,
                    failure,
                    schema_text,
                    seeded_text,
                    tests_text,
                    written,
                    iteration,
                    out_dir,
                    dev_playbook,
                    review,
                )
                dev_attempts += 1
                stopped_role = "Tess"
                if review_approved and route == "none":
                    break
                if route == "ava":
                    retry_ava = True
                    feedback = failure
                    continue
                if signature and signature == last_signature:
                    stop = "repeated_failure"
                    stop_detail = "same failure twice in a row"
                    stopped_role = "Dev"
                    _halt(tracer, decisions, "repeated_failure", iteration, signature)
                    break
                last_signature = signature
                if dev_attempts >= max_dev_attempts:
                    stop = "dev_attempts"
                    stop_detail = f"{max_dev_attempts} Dev attempts"
                    stopped_role = "Dev"
                    _halt(tracer, decisions, "max_dev_attempts", iteration, f"cap {max_dev_attempts}")
                    break
            else:
                stop = "budget_iterations"
                stop_detail = "iteration cap"
                stopped_role = "Tess"
                exhausted = GuardrailDecision(
                    name="max_iterations",
                    fired=True,
                    allowed=False,
                    reason=f"Stopped after {policy.max_iterations} iterations without Tess's approval.",
                )
                decisions.append(exhausted)
                tracer.event("guardrail", exhausted.name, ok=False, detail=exhausted.model_dump())
                _log(exhausted)
            if review_approved and route == "none":
                stopped_role = "Dex"
                stop = await _dex_and_leo(
                    spec,
                    scenario,
                    skills,
                    providers,
                    tracer,
                    budget,
                    policy,
                    workspace,
                    client,
                    decisions,
                    max_output_tokens,
                    written,
                    tests_passed,
                    out_dir,
                    live,
                )
                if stop == "approved":
                    stopped_role = ""
                    stop_detail = ""
                else:
                    stopped_role = "Leo"
                    stop_detail = "no-go"
    except BaseException as exc:
        root = unwrap_error(exc)
        if isinstance(root, (KeyboardInterrupt, SystemExit)):
            raise
        active = _ACTIVE_ROLE.get()
        if active:
            stopped_role = active
        if isinstance(root, BudgetExceeded):
            stop = root.kind
            stop_detail = str(root)
        else:
            stop = "error"
            stop_detail = f"{type(root).__name__}: {root}"
        tracer.event(
            "stop",
            stop,
            ok=False,
            detail={"reason": stop_detail, "role": stopped_role, "error_type": type(root).__name__},
        )
    else:
        tracer.event(
            "stop",
            stop,
            ok=stop == "approved",
            detail={"iterations": iterations, "role": stopped_role or "complete"},
        )
    pipeline_line = _pipeline_line(stop, stopped_role or "Tess", stop_detail)
    print(pipeline_line)
    _artifact(out_dir, "pipeline.txt", pipeline_line)
    report = SpecReport(
        id=spec.id,
        title=scenario.title,
        passed=stop == "approved",
        iterations=iterations,
        steps=budget.steps,
        cost_usd=round(budget.cost, 6),
        tokens=budget.tokens + budget.plan_tokens,
        input_tokens=budget.input_tokens,
        output_tokens=budget.output_tokens,
        cached_input_tokens=budget.cached_input_tokens,
        cache_write_tokens=budget.cache_write_tokens,
        wall_time_s=round(time.perf_counter() - started_at, 3),
        provider=_provider_label(providers),
        model=str(getattr(providers["dev"], "model", "")),
        role_models={
            role: f"{getattr(item, 'name', '')}/{getattr(item, 'model', '')}" for role, item in providers.items()
        },
        dev_attempts=dev_attempts,
        tests_visible=show_tests,
        stop_reason=stop if stop != "error" else f"error: {stop_detail or 'unknown'}",
        tests_passed=tests_passed,
        review_approved=review_approved and stop == "approved",
        trace_path=str(out_dir / "trace.jsonl"),
        pr_status="pending",
        mode="live" if live else "replay",
        stopped_role="" if stop == "approved" else stopped_role,
    )
    (out_dir / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return report, decisions


PERSONA_ORDER = ("riya", "ava", "dev", "tess", "dex", "leo")


def _provider_label(providers: dict[str, LLMProvider]) -> str:
    names = sorted({str(getattr(item, "name", "")) for item in providers.values()})
    return names[0] if len(names) == 1 else "+".join(names)


def _halt(tracer: Tracer, decisions: list[GuardrailDecision], name: str, iteration: int, detail: str) -> None:
    decision = GuardrailDecision(
        name=name,
        fired=True,
        allowed=False,
        reason=f"Stopped Dev at iteration {iteration}: {detail.splitlines()[0] if detail else name}",
        iteration=iteration,
    )
    decisions.append(decision)
    tracer.event("guardrail", name, ok=False, iteration=iteration, detail=decision.model_dump())
    _log(decision)


_ACTIVE_ROLE: contextvars.ContextVar[str] = contextvars.ContextVar("flowsmith_active_role", default="")
_DEV_LIMIT: contextvars.ContextVar[asyncio.Semaphore | None] = contextvars.ContextVar(
    "flowsmith_dev_limit", default=None
)


def ensure_dev_limit() -> None:
    """At most three Dev model calls at once, shared by every spec in this run."""
    if _DEV_LIMIT.get() is None:
        _DEV_LIMIT.set(asyncio.Semaphore(3))


def _dev_slots() -> asyncio.Semaphore:
    ensure_dev_limit()
    slots = _DEV_LIMIT.get()
    assert slots is not None
    return slots


def _note_role(role: str) -> None:
    """Remember which role is inside a model call so a timeout names that role."""
    _ACTIVE_ROLE.set(PERSONAS.get(role, (role, ""))[0])


async def _riya_and_ava(
    spec: SpecDoc,
    scenario: Scenario,
    skills: dict[str, Skill],
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    client: WorkspaceClient,
    cap: int,
    out_dir: Path,
) -> tuple[int, DesignDoc]:
    del scenario
    system, user = riya_prompt(spec, skills["riya"])
    call = await _ask(
        providers["riya"],
        tracer,
        budget,
        role="riya",
        system=system,
        user=user,
        scenario=spec.id,
        iteration=0,
        model=RequirementsDoc,
        cap=output_cap("riya", cap),
    )
    requirements = call.parsed
    if not isinstance(requirements, RequirementsDoc):
        raise TypeError("riya did not return requirements")
    text = render_requirements(requirements)
    _artifact(out_dir, "requirements.md", text)
    written = await _put(client, tracer, budget, policy, workspace, "requirements.md", text, 0, 0)
    rules = _count(len(requirements.business_rules), "rule")
    entities = _count(len(requirements.entities), "entity", "entities")
    _emit(
        tracer,
        call,
        "riya",
        f"requirements written, {rules}, {entities}",
        ok=True,
        iteration=0,
        inputs=[spec.path],
        outputs=["requirements.md"],
    )
    return await _ava(
        spec,
        skills["ava"],
        providers,
        tracer,
        budget,
        policy,
        workspace,
        client,
        cap,
        text,
        written,
        0,
        out_dir,
        "",
    )


async def _ava(
    spec: SpecDoc,
    skill: Skill,
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    client: WorkspaceClient,
    cap: int,
    requirements_md: str,
    written: int,
    iteration: int,
    out_dir: Path,
    feedback: str,
) -> tuple[int, DesignDoc]:
    system, user = ava_prompt(spec, skill, requirements_md, feedback)
    call = await _ask(
        providers["ava"],
        tracer,
        budget,
        role="ava",
        system=system,
        user=user,
        scenario=spec.id,
        iteration=iteration,
        model=DesignDoc,
        cap=output_cap("ava", cap),
    )
    design = call.parsed
    if not isinstance(design, DesignDoc):
        raise TypeError("ava did not return a design")
    if not design.design_md.strip():
        design.design_md = f"# {spec.title}\n\n{design.summary}\n"
    design, call = await _settle_contract(
        design,
        call,
        spec=spec,
        skill=skill,
        providers=providers,
        tracer=tracer,
        budget=budget,
        requirements_md=requirements_md,
        feedback=feedback,
        iteration=iteration,
        cap=cap,
    )
    fixed, _signatures, _tables = autofix_contract(spec.body, design.contract_yaml, spec.id)
    design.contract_yaml = fixed
    _artifact(out_dir, "design.md", design.design_md)
    _artifact(out_dir, "contract.yaml", design.contract_yaml)
    written = await _put(client, tracer, budget, policy, workspace, "design.md", design.design_md, iteration, written)
    written = await _put(
        client, tracer, budget, policy, workspace, "contract.yaml", design.contract_yaml, iteration, written
    )
    functions, tables = contract_counts(design.contract_yaml)
    _emit(
        tracer,
        call,
        "ava",
        f"contract written, {_count(functions, 'function')}, {_count(tables, 'table')}",
        ok=True,
        iteration=iteration,
        inputs=["requirements.md"],
        outputs=["design.md", "contract.yaml"],
    )
    return written, design


def _yaml_problem(text: str) -> str:
    if not text.strip():
        return ""
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return str(exc)
    return ""


def _locked_contract(spec: SpecDoc) -> str:
    fixed, _signatures, _tables = autofix_contract(spec.body, "", spec.id)
    return fixed


async def _settle_contract(
    design: DesignDoc,
    call: ModelCall,
    *,
    spec: SpecDoc,
    skill: Skill,
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    requirements_md: str,
    feedback: str,
    iteration: int,
    cap: int,
) -> tuple[DesignDoc, ModelCall]:
    """Fill an empty contract, or retry invalid YAML once and then use the lock."""
    problem = _yaml_problem(design.contract_yaml)
    if problem:
        system, user = ava_prompt(spec, skill, requirements_md, feedback)
        user += (
            "\n\nThe previous contract_yaml was invalid YAML: "
            + problem
            + "\nReturn contract_yaml as one YAML string. Keep summary and design_md."
        )
        retried = await _ask(
            providers["ava"],
            tracer,
            budget,
            role="ava",
            system=system,
            user=user,
            scenario=spec.id,
            iteration=iteration,
            model=DesignDoc,
            cap=output_cap("ava", cap),
        )
        parsed = retried.parsed
        if isinstance(parsed, DesignDoc):
            if parsed.summary.strip():
                design.summary = parsed.summary
            if parsed.design_md.strip():
                design.design_md = parsed.design_md
            design.contract_yaml = parsed.contract_yaml
            if parsed.responses:
                design.responses = list(parsed.responses)
            call = retried
        problem = _yaml_problem(design.contract_yaml)
        if problem:
            design.contract_yaml = _locked_contract(spec)
            line = "plan autofix: replaced invalid contract"
            print(line)
            tracer.event("plan_signoff", "autofix", ok=True, iteration=iteration, detail={"line": line})
        return design, call
    if not design.contract_yaml.strip():
        design.contract_yaml = _locked_contract(spec)
        line = "plan autofix: filled empty contract"
        print(line)
        tracer.event("plan_signoff", "autofix", ok=True, iteration=iteration, detail={"line": line})
    return design, call


def _provided_files(workspace: Path, scenario: Scenario) -> list[str]:
    """Modules from earlier specs that are already on disk. Dev must not rewrite them."""
    present: list[str] = []
    owned = set(scenario.files)
    for other in SCENARIOS.values():
        if other.id == scenario.id:
            continue
        for relative in other.files:
            if relative in owned or relative in present:
                continue
            if (workspace / relative).is_file():
                present.append(relative)
    return present


async def _run_plan_gate(
    spec: SpecDoc,
    skills: dict[str, Skill],
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    client: WorkspaceClient,
    cap: int,
    out_dir: Path,
    design: DesignDoc,
    written: int,
    live: bool,
) -> tuple[int, DesignDoc, bool]:
    """Review Ava's plan before Dev starts. Mock sign-offs do not call the model."""
    requirements = (workspace / "requirements.md").read_text(encoding="utf-8")
    history: list[PlanSignoff] = []
    rounds = max(1, policy.plan_max_rounds)
    feedback = ""
    for round_no in range(1, rounds + 1):
        if round_no > 1:
            written, design = await _ava(
                spec,
                skills["ava"],
                providers,
                tracer,
                budget,
                policy,
                workspace,
                client,
                cap,
                requirements,
                written,
                round_no,
                out_dir,
                feedback,
            )
        fixed, signature_fixes, table_fixes = autofix_contract(spec.body, design.contract_yaml, spec.id)
        autofix_line = f"plan autofix: {signature_fixes} signatures, {table_fixes} tables"
        print(autofix_line)
        tracer.event("plan_signoff", "autofix", ok=True, iteration=round_no, detail={"line": autofix_line})
        design.contract_yaml = fixed
        (workspace / "contract.yaml").write_text(
            fixed if fixed.endswith("\n") else fixed + "\n",
            encoding="utf-8",
        )
        _artifact(out_dir, "contract.yaml", design.contract_yaml)
        plan = materialize_plan(spec, design.contract_yaml)
        plan.responses = list(design.responses)
        findings = plan_findings(spec.body, design.contract_yaml, policy.allow_write_globs, spec.id)
        signoffs: list[PlanSignoff] = []
        if findings:
            signoffs.append(PlanSignoff(round=round_no, role="tess", verdict="changes", items=findings))
        else:
            signoffs.append(PlanSignoff(round=round_no, role="tess", verdict="go", items=[]))
            for role in ("riya", "dev", "dex", "leo"):
                if live and round_no > max(1, policy.plan_review_blocking_rounds):
                    # Reviewers already had their blocking round. Tess's deterministic check gates this one.
                    note = "not re-asked: the review round limit is reached, and Tess's plan check passed"
                    signoffs.append(PlanSignoff(round=round_no, role=role, verdict="go", items=[note]))  # type: ignore[arg-type]
                    continue
                signoffs.append(
                    await _reviewer_signoff(
                        role,
                        round_no=round_no,
                        spec=spec,
                        skills=skills,
                        providers=providers,
                        tracer=tracer,
                        budget=budget,
                        cap=cap,
                        live=live,
                        requirements=requirements,
                        plan=plan,
                        allow_globs=policy.allow_write_globs,
                        design_md=design.design_md,
                    )
                )
        history.extend(signoffs)
        _artifact(out_dir, "plan/plan.yaml", yaml.safe_dump(plan.model_dump(), sort_keys=False))
        _artifact(out_dir, "plan/signoffs.jsonl", "".join(f"{item.model_dump_json()}\n" for item in history))
        _log_signoffs(tracer, providers, signoffs, round_no)
        if len(signoffs) == 5 and all(item.verdict == "go" for item in signoffs):
            line = f"plan approved: 5/5 go after {round_no} rounds"
            print(line)
            tracer.event("plan_signoff", "plan", ok=True, iteration=round_no, detail={"line": line})
            return written, design, True
        feedback = review_checklist(signoffs) or "plan review requested changes"
    return written, design, False


async def _reviewer_signoff(
    role: str,
    *,
    round_no: int,
    spec: SpecDoc,
    skills: dict[str, Skill],
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    cap: int,
    live: bool,
    requirements: str,
    plan: object,
    allow_globs: list[str],
    design_md: str = "",
) -> PlanSignoff:
    from flowsmith.models import ExecutionPlan

    assert isinstance(plan, ExecutionPlan)
    if not live:
        items = reviewer_items(
            role,
            requirements_md=requirements,
            plan=plan,
            allow_globs=allow_globs,
            spec_id=spec.id,
        )
        verdict = "go" if not items else "changes"
        return PlanSignoff(round=round_no, role=role, verdict=verdict, items=items)  # type: ignore[arg-type]
    dumped = yaml.safe_dump(plan.model_dump(), sort_keys=False)
    system, user = plan_review_prompt(
        role,
        skills[role],
        dumped,
        requirements,
        design_md,
        list(plan.responses),
    )
    signoff, call = await _ask_reviewer(
        role,
        round_no=round_no,
        spec=spec,
        providers=providers,
        tracer=tracer,
        budget=budget,
        cap=cap,
        system=system,
        user=user,
    )
    signoff = _with_usage(signoff, call)
    if signoff.verdict != "changes" or not signoff.items:
        return signoff
    interface = plan.interface or locked_interface_text(spec)
    blocking = [
        item
        for item in signoff.items
        if not item_out_of_scope(item, spec.body, interface) and item_grounded(item, spec.body, interface)
    ]
    if not blocking:
        return signoff.model_copy(update={"verdict": "go"})
    signoff = signoff.model_copy(update={"verdict": "changes", "items": blocking})
    if not all(item_covered_by_lock(item, spec.body, interface) for item in signoff.items):
        return signoff
    note = (
        "Re-check the full plan below. It is not truncated. "
        "The locked interface already contains what you flagged. "
        "Say go when those items are present.\n" + "\n".join(f"- {item}" for item in signoff.items) + "\n\n"
    )
    rechecked, recall = await _ask_reviewer(
        role,
        round_no=round_no,
        spec=spec,
        providers=providers,
        tracer=tracer,
        budget=budget,
        cap=cap,
        system=system,
        user=note + user,
    )
    rechecked = _with_usage(rechecked, recall)
    if rechecked.verdict != "changes":
        return rechecked
    rechecked_blocking = [
        item
        for item in rechecked.items
        if not item_out_of_scope(item, spec.body, interface) and item_grounded(item, spec.body, interface)
    ]
    if not rechecked_blocking:
        return rechecked.model_copy(update={"verdict": "go"})
    if all(item_covered_by_lock(item, spec.body, interface) for item in rechecked_blocking):
        return rechecked.model_copy(update={"verdict": "go", "items": []})
    return rechecked.model_copy(update={"verdict": "changes", "items": rechecked_blocking})


async def _ask_reviewer(
    role: str,
    *,
    round_no: int,
    spec: SpecDoc,
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    cap: int,
    system: str,
    user: str,
) -> tuple[PlanSignoff, ModelCall | None]:
    try:
        call = await _ask(
            _reviewer_provider(providers, role),
            tracer,
            budget,
            role=role,  # type: ignore[arg-type]
            system=system,
            user=user,
            scenario=spec.id,
            iteration=round_no,
            model=PlanVerdict,
            cap=output_cap(role, cap),
        )
    except ValueError as exc:
        return PlanSignoff(round=round_no, role=role, verdict="changes", items=[str(exc)]), None
    parsed = call.parsed
    if not isinstance(parsed, PlanVerdict):
        missed = PlanSignoff(
            round=round_no,
            role=role,
            verdict="changes",
            items=["reviewer did not return a verdict"],
        )
        return missed, call
    verdict = parsed.verdict if parsed.verdict in {"go", "changes"} else "changes"
    return PlanSignoff(round=round_no, role=role, verdict=verdict, items=list(parsed.items)), call


def _reviewer_provider(providers: dict[str, LLMProvider], role: str) -> LLMProvider:
    """The plan_review provider, when configured, answers for all four LLM plan reviewers."""
    return providers.get("plan_review") or providers[role]


def _with_usage(signoff: PlanSignoff, call: ModelCall | None) -> PlanSignoff:
    if call is None:
        return signoff
    return signoff.model_copy(
        update={
            "tokens": signoff.tokens + call.input_tokens + call.output_tokens,
            "cost_usd": signoff.cost_usd + call.cost_usd,
            "seconds": signoff.seconds + call.seconds,
        }
    )


def _log_signoffs(
    tracer: Tracer,
    providers: dict[str, LLMProvider],
    signoffs: list[PlanSignoff],
    round_no: int,
) -> None:
    for item in signoffs:
        if item.role == "tess":
            provider_name, model = "deterministic", "plan-check"
        else:
            provider = _reviewer_provider(providers, item.role)
            provider_name, model = provider.name, str(provider.model)
        if item.verdict == "go":
            action = "plan go" if not item.items else f"plan go, note: {item.items[0]}"
        else:
            action = f"plan changes: {short_findings(item.items) or (item.items[0] if item.items else 'changes')}"
        line = persona_line(
            item.role,
            action,
            item.tokens,
            item.cost_usd,
            provider_name,
            model,
            seconds=item.seconds,
        )
        print(line)
        tracer.event(
            "plan_signoff",
            item.role,
            ok=item.verdict == "go",
            iteration=round_no,
            tokens_in=item.tokens,
            tokens_out=0,
            cost_usd=item.cost_usd,
            detail={"line": line, "items": item.items, "seconds": item.seconds},
        )


def _dev_prefix(
    skill: Skill,
    contract: str,
    allow_globs: list[str],
    playbook: bool,
    spec: SpecDoc,
    *,
    prior_files: list[str] | None = None,
    create_files: list[str] | None = None,
    seeded_text: str = "",
    tests_text: str = "",
    library_text: str = "",
) -> str:
    """Stable Dev prefix. Seeded source, tests, and skills stay here so they can be cached."""
    from flowsmith.live import spec_without_contract

    system = dev_system(skill, contract, allow_globs, locked_interface_text(spec), spec_without_contract(spec.body))
    if playbook:
        system += "\n\n" + render_dev_playbook(contract)
    system += "\n\n" + _writable_paths(create_files or [], prior_files or [], allow_globs)
    if seeded_text.strip():
        system += "\n\n" + seeded_text.strip()
    if tests_text.strip():
        system += "\n\n" + tests_text.strip()
    if library_text.strip():
        system += "\n\n" + library_text.strip()
    return system


def _writable_paths(create_files: list[str], prior_files: list[str], allow_globs: list[str]) -> str:
    writable = "\n".join(f"- {path}" for path in create_files) or "- (none)"
    readonly = "\n".join(f"- {path}" for path in prior_files) or "- (none)"
    globs = ", ".join(allow_globs) or "(none)"
    return (
        "## Writable paths\n"
        "Write only these paths. A path that is not in this list is denied.\n"
        f"{writable}\n\n"
        "## Read-only seeded files\n"
        "These files are already in the workspace. Do not edit them.\n"
        f"{readonly}\n\n"
        f"Allowlist globs, for reference: {globs}. "
        "If one of the writable files is already on disk and a function raises NotImplementedError, "
        "keep every signature and replace that body."
    )


def remap_written_path(path: str, create_files: list[str], prior_files: list[str]) -> str | None:
    """Return the spec path for a file, or None when it should be dropped.

    A root file or a seeded path is remapped when exactly one writable file has the same basename.
    """
    norm = path.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    prior = {item.replace("\\", "/") for item in prior_files}
    creates = [item.replace("\\", "/") for item in create_files]
    if norm in creates and norm not in prior:
        return norm
    base = Path(norm).name
    matches = [item for item in creates if Path(item).name == base and item not in prior]
    if len(matches) == 1:
        return matches[0]
    return None


def _dev_repair_prompt(
    create_files: list[str],
    prior_files: list[str],
    denials: list[str],
    empty: bool,
) -> str:
    """Immediate Dev retry. No Tess call, and no earlier history."""
    allowed = ", ".join(create_files) or "(none)"
    readonly = ", ".join(prior_files) or "(none)"
    lines: list[str] = []
    if empty:
        lines.append(
            "You returned 0 files. Reply with one JSON object and no markdown fence. "
            'JSON shape: {"summary": str, "files": [{"path": str, "content": str}]}. '
            "Each file uses the keys path and content. Do not use filename, file, code, or body. "
            f"Required paths: {allowed}."
        )
    if denials:
        lines.append("\n".join(denials))
    lines.append(f"allowed paths: {allowed}. Read-only seeded files: {readonly}.")
    return "\n\n".join(lines)


def _revise_file(
    provider: LLMProvider,
    tracer: Tracer,
    budget: Budget,
    scenario: str,
    iteration: int,
    cap: int,
    user: str,
    path: str,
    errors: list[str],
) -> str:
    """Ask Dev for one corrected file. This is not a Tess review."""
    detail = "\n".join(errors)
    call = _ask_sync(
        provider,
        tracer,
        budget,
        role="dev",
        system="Rewrite the one file so it passes the validator. JSON keys: summary, files.",
        user=(
            f"{user}\n\nValidation failed for {path}:\n{detail}\n"
            "Return a change set that contains only the corrected file."
        ),
        scenario=scenario,
        iteration=iteration,
        model=ChangeSet,
        cap=output_cap("dev", cap),
    )
    parsed = call.parsed
    if isinstance(parsed, ChangeSet):
        for item in parsed.files:
            if item.path.replace("\\", "/") == path.replace("\\", "/"):
                return item.content
        if parsed.files:
            return parsed.files[0].content
    return ""


def _polish_change(
    change: ChangeSet,
    contract_text: str,
    revise,
) -> tuple[ChangeSet, list[str]]:
    """Validate each contract file before it is written. Up to 3 drafts per file."""
    required = contract_module_names(contract_text)
    kept: list[FileWrite] = []
    notes: list[str] = []
    for item in change.files:
        path = item.path.replace("\\", "/")
        names = required.get(path, [])
        if not path.startswith("warehouse/") or not path.endswith(".py"):
            notes.append(f"validate denied: {path} is not a warehouse module in the contract")
            continue
        content, errors = polish(path, item.content, names, revise)
        if content is None:
            notes.append(f"validate denied: {path}: {'; '.join(errors)}")
            continue
        kept.append(FileWrite(path=path, content=content))
    return ChangeSet(summary=change.summary, files=kept), notes


def _prod_skills(spec: SpecDoc, workspace: Path, tracer: Tracer, policy: Policy) -> str:
    """Leo records catalog skills for the staging prod check. Failures stay in the trace."""
    del policy
    if spec.id != "staging_ingest" or not (workspace / "data").is_dir():
        return ""
    from flowsmith.skills import SkillContext, execute

    ctx = SkillContext(workspace)
    lines: list[str] = []
    calls = (
        (
            "staging_ingest",
            {"db_path": "prod/staging_skill.duckdb", "data_dir": "data", "tables": "policyholders", "mode": "replace"},
        ),
        (
            "dq_rules",
            {
                "db_path": "prod/staging_skill.duckdb",
                "table": "stg_policyholders",
                "required_columns": "policyholder_id,name",
                "grain": "policyholder_id",
            },
        ),
    )
    for name, inputs in calls:
        try:
            _output, record = execute(name, inputs, ctx, tracer)
            line = f"skill {record.skill}@{record.version}: {record.status}, hash {record.inputs_hash}"
        except Exception as exc:
            line = f"skill error: {name}: {exc}"
        print(line)
        lines.append(line)
        if line.startswith("skill error"):
            break
    return "; ".join(lines)


async def _dev_and_tess(
    spec: SpecDoc,
    scenario: Scenario,
    skills: dict[str, Skill],
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    policy_path: Path,
    workspace: Path,
    client: WorkspaceClient,
    reference: Path,
    decisions: list[GuardrailDecision],
    lessons: Lessons,
    cap: int,
    dev_prefix: str,
    contract_text: str,
    design_md: str,
    failure: str,
    schema_text: str,
    seeded_text: str,
    tests_text: str,
    written: int,
    iteration: int,
    out_dir: Path,
    dev_playbook: bool = False,
    review: bool = False,
) -> tuple[int, str, str, bool, bool, str]:
    """One Dev attempt, then Tess's deterministic check.

    Returns written bytes, the failure text for the next attempt, the route,
    whether pytest passed, whether Tess approved, and the stop signature.
    """
    del policy_path, seeded_text, tests_text
    from flowsmith.live import module_ownership
    from flowsmith.policy import find_repo_root as _repo_root
    from flowsmith.skill_library import render_skills as _render_skills
    from flowsmith.skill_library import select_library as _select_library

    prior_files, create_files = module_ownership(spec.id)
    _stable_skills = _select_library(
        _repo_root() / "skills" / "library",
        spec_id=spec.id,
        spec_text=spec.body,
        failure="",
    )
    print(f"skills loaded: {', '.join(item.name for item in _stable_skills) or '(none)'}", flush=True)
    use_edits = iteration > 1
    if use_edits:
        full_user = dev_user(
            design_md,
            failure,
            current_files=_current_sources(workspace, create_files),
            retry=True,
        )
        user = f"{full_user}\n\n{EDIT_INSTRUCTIONS}"
    else:
        full_user = ""
        user = dev_user(
            design_md,
            failure,
            prior_files,
            create_files,
            schema=schema_text,
        )
    from flowsmith.skeletons import ensure_skeletons

    ensure_skeletons(workspace, spec.id)
    written_paths = []
    denied_lines: list[str] = []
    denials: list[str] = []
    patch_problems: list[str] = []
    for empty_try in range(2):
        if empty_try == 1 and patch_problems:
            # One fallback: the edits did not apply, so ask for whole files.
            user = (
                f"{full_user}\n\nYour search/replace edits did not apply:\n"
                + "\n".join(patch_problems)
                + "\nReturn the full contents of every file you change. "
                + 'JSON shape: {"summary": str, "files": [{"path": str, "content": str}]}.'
            )
        elif empty_try == 1:
            user = (
                "You returned no files. Return full contents of: "
                + ", ".join(create_files)
                + ".\nJSON keys: summary, files. Each file is an object with path and content.\n"
                + "\n".join(denied_lines)
            )
        try:
            call = await _ask(
                providers["dev"],
                tracer,
                budget,
                role="dev",
                system=dev_prefix,
                user=user,
                scenario=spec.id,
                iteration=iteration,
                model=ChangeSet,
                cap=output_cap("dev", cap),
            )
            change = call.parsed
            if not isinstance(change, ChangeSet):
                raise TypeError("dev did not return a change set")
            validate_notes: list[str] = []
        except ValueError as exc:
            change = ChangeSet(summary="invalid JSON", files=[])
            dev_provider = providers["dev"]
            problem = _dev_repair_prompt(create_files, prior_files, [f"dev did not return valid JSON: {exc}"], True)
            preview = getattr(exc, "preview", "")
            finish = getattr(exc, "finish_reason", "")
            call = ModelCall(
                change,
                getattr(exc, "input_tokens", 0),
                getattr(exc, "output_tokens", 0),
                getattr(exc, "cost_usd", 0.0),
                model=str(getattr(dev_provider, "model", "")),
                provider=str(getattr(dev_provider, "name", "")),
                seconds=getattr(exc, "seconds", 0.0),
                cached_input_tokens=getattr(exc, "cached", 0),
            )
            detail = "invalid JSON, 0 files"
            if finish or preview:
                detail += f", finish={finish or 'unknown'}, preview={preview}"
            _emit(
                tracer,
                call,
                "dev",
                detail,
                ok=False,
                iteration=iteration,
                inputs=["design.md", "contract.yaml"],
                outputs=[],
            )
            lessons.append_failure(spec.id, iteration, problem)
            return written, problem, "dev", False, False, stop_signature(problem)
        patch_problems = []
        if change.edits:
            edited, patch_problems = apply_edits(
                workspace,
                change.edits,
                lambda path: remap_written_path(path, create_files, prior_files),
            )
            if patch_problems:
                _emit(
                    tracer,
                    call,
                    "dev",
                    f"{_count(len(change.edits), 'edit')} did not apply; " + "; ".join(patch_problems[:3]),
                    ok=False,
                    iteration=iteration,
                    inputs=["current files"],
                    outputs=[],
                )
                if empty_try == 0:
                    continue
            edited_paths = {item.path for item in edited}
            kept = [item for item in change.files if item.path not in edited_paths]
            change = ChangeSet(summary=change.summary, files=kept + edited)
        change, cut_notes = drop_cut_files(change, getattr(call, "finish_reason", ""))
        validate_notes.extend(cut_notes)
        if dev_playbook and change.files:
            change, polished = _polish_change(
                change,
                contract_text,
                lambda path, errors, _user=user: _revise_file(
                    providers["dev"],
                    tracer,
                    budget,
                    spec.id,
                    iteration,
                    cap,
                    _user,
                    path,
                    errors,
                ),
            )
            validate_notes.extend(polished)
        elif str(getattr(providers["dev"], "name", "")) != "mock":
            for item in change.files:
                stubs = stub_errors(item.content)
                if stubs:
                    validate_notes.append(f"stub kept: {item.path} ({'; '.join(stubs)})")
        denied_lines = list(validate_notes)
        accepted_files: list[FileWrite] = []
        seen_targets: set[str] = set()
        for item in change.files:
            target = remap_written_path(item.path, create_files, prior_files)
            original = item.path.replace("\\", "/").lstrip("/")
            if target is None:
                denied_lines.append(f"write denied: {original}")
                continue
            if target != original:
                denied_lines.append(f"write denied: {original} -> {target}")
            if target in seen_targets:
                continue
            seen_targets.add(target)
            accepted_files.append(FileWrite(path=target, content=item.content))
        written_paths = []
        denials = []
        for item in accepted_files:
            safe_name = item.path.replace("\\", "/")
            _artifact(out_dir, f"dev/{safe_name}", item.content)
            accepted, notes, written = await _write_one(
                client, tracer, budget, policy, workspace, item.path, item.content, iteration, written
            )
            if accepted:
                written_paths.append(item.path)
            else:
                detail = format_write_denial(item.path, notes, create_files or policy.allow_write_globs)
                denied_lines.append(detail if detail.startswith("write denied:") else f"write denied: {item.path}")
        if denied_lines:
            denied_path = out_dir / "artifacts" / "write-denied.txt"
            denied_path.parent.mkdir(parents=True, exist_ok=True)
            previous = denied_path.read_text(encoding="utf-8") if denied_path.is_file() else ""
            denied_path.write_text(previous + "\n".join(denied_lines) + "\n", encoding="utf-8")
        if written_paths:
            dev_action = f"code written, {_count(len(written_paths), 'file')}"
        else:
            dev_action = "no files. Return full contents of: " + ", ".join(create_files)
        if denied_lines:
            dev_action += "; " + "; ".join(denied_lines)
        _emit(
            tracer,
            call,
            "dev",
            dev_action,
            ok=bool(written_paths) and not denied_lines,
            iteration=iteration,
            inputs=["design.md", "contract.yaml"],
            outputs=written_paths,
        )
        if written_paths or empty_try == 1:
            break
    if not written_paths:
        problem = "You returned no files. Return full contents of: " + ", ".join(create_files)
        if patch_problems:
            problem = "Your search/replace edits did not apply:\n" + "\n".join(patch_problems) + "\n" + problem
        lessons.append_failure(spec.id, iteration, problem)
        return written, problem, "dev", False, False, stop_signature(problem)
    for relative in scenario.tests:
        if (workspace / relative).is_file():
            continue
        oracle = (reference / relative).read_text(encoding="utf-8")
        written = await _put(client, tracer, budget, policy, workspace, relative, oracle, iteration, written)
    ruff_paths = [path for path in scenario.files if path.endswith(".py")]
    if not denials:
        autofix(policy, workspace, ruff_paths)
        for relative in ruff_paths:
            fixed = workspace / relative
            if fixed.is_file():
                _artifact(out_dir, f"dev/{relative}", fixed.read_text(encoding="utf-8"))
    gap = design_gaps(spec.body, contract_text, policy.allow_write_globs)
    outside = paths_outside_contract(contract_text, written_paths)
    denial_text = "\n".join(denials)
    impl_gap = ""
    code_items: list[str] = []
    tests_passed = False
    ruff_ok = True
    ruff_text = ""
    pytest_text = ""
    if gap or denials:
        tracer.event(
            "note",
            "contract_check",
            ok=False,
            iteration=iteration,
            detail={"reason": (gap or impl_gap)[:500]},
        )
    else:
        tracer.event("note", "contract_check", ok=True, iteration=iteration, detail={"reason": "names present"})
        early, findings = interface_rejection(workspace, spec, contract_text)
        if early:
            action = "sent back to Dev, " + contract_summary(findings)
            line = persona_line("tess", action, 0, 0.0, "deterministic", "interface-check", seconds=0)
            print(line)
            tracer.event("note", "interface_check", ok=False, iteration=iteration, detail={"line": line})
            _artifact(out_dir, "tess-interface.txt", early)
            lessons.append_failure(spec.id, iteration, early)
            short = "\n".join(findings)
            if failure_signature(short) and failure_signature(short) == failure_signature(failure):
                short = "Your previous fix did not change the outcome. Try a different approach.\n" + short
            return written, short, "dev", False, False, stop_signature("\n".join(findings))
        pytest_text, tests_passed, command = await _pytest(client, tracer, budget, policy, iteration)
        if pytest_text:
            _artifact(out_dir, "pytest.txt", pytest_text)
        decisions.append(command)
        ruff_command, ruff_ok, ruff_text = ruff_check(policy, workspace, ruff_paths)
        ruff_command.iteration = iteration
        decisions.append(ruff_command)
        budget.begin_step()
        tracer.event(
            "tool",
            "ruff",
            ok=ruff_ok,
            iteration=iteration,
            step=True,
            detail={"preview": ruff_text[:500]},
        )
        tracer.event(
            "guardrail",
            ruff_command.name,
            ok=ruff_command.allowed,
            iteration=iteration,
            detail=ruff_command.model_dump(),
        )
        _log(ruff_command)
        code_items = code_findings(workspace, spec.body, contract_text, spec.id)
        if outside:
            code_items.append(outside)
        if code_items:
            impl_gap = "\n".join(code_items)
    if denials:
        tests_passed = False
        ruff_ok = False
    route = feedback_route(design_gap=gap, impl_gap=impl_gap or denial_text, tests_passed=tests_passed, ruff_ok=ruff_ok)
    # Tess is deterministic: the route comes from the contract check, pytest, and ruff.
    # An LLM reviewer runs only on a green build with --review, and it only adds notes.
    verdict = TessVerdict(
        approved=route == "none",
        route=route,  # type: ignore[arg-type]
        notes=["Verdict from the contract check, pytest, and ruff. No model call."],
        requested_changes=[],
    )
    tess_call = ModelCall(verdict, 0, 0, 0.0, model="pytest", provider="deterministic")
    if route == "none" and review:
        evidence = (
            f"Spec id: {spec.id}\n"
            "Contract check: (none)\n\n"
            f"Pytest:\n{pytest_feedback(pytest_text) if pytest_text else '(not run)'}\n\n"
            f"Ruff:\n{(ruff_text or '(not run)')[:800]}\n\n"
            f"Current files:\n{_current_sources(workspace, create_files)}"
        )
        skill_block = _render_skills(_stable_skills)
        if skill_block:
            evidence = f"{evidence}\n\n{skill_block}"
        system, tess_user = tess_prompt(skills["tess"], evidence)
        try:
            review_call = await _ask(
                providers["tess"],
                tracer,
                budget,
                role="tess",
                system=system,
                user=tess_user,
                scenario=spec.id,
                iteration=iteration,
                model=TessVerdict,
                cap=output_cap("tess", cap),
                hints={"tests_passed": True, "route": "none"},
            )
            opinion = review_call.parsed
            if isinstance(opinion, TessVerdict):
                verdict.notes.extend(f"review: {item}" for item in opinion.notes + opinion.requested_changes)
                tess_call = ModelCall(
                    verdict,
                    review_call.input_tokens,
                    review_call.output_tokens,
                    review_call.cost_usd,
                    model=review_call.model,
                    provider=review_call.provider,
                    seconds=review_call.seconds,
                    cached_input_tokens=review_call.cached_input_tokens,
                )
        except ValueError:
            verdict.notes.append("review: the reviewer did not return valid JSON; ignored")
    note = ruff_summary(ruff_text) if ruff_text and not ruff_ok else ""
    contract_note = contract_summary(code_items) if code_items else ""
    action = tess_action(
        route,
        impl_gap=impl_gap,
        tests_passed=tests_passed,
        write_denied=bool(denials),
        ruff_note=note,
        contract_note=contract_note,
    )
    _artifact(out_dir, "tess.json", verdict.model_dump_json(indent=2))
    _emit(
        tracer,
        tess_call,
        "tess",
        action,
        ok=verdict.approved,
        iteration=iteration,
        inputs=["contract.yaml", "pytest", "ruff"],
        outputs=["verdict"],
    )
    detail = dev_retry_detail(
        denial_text=denial_text,
        impl_gap=impl_gap,
        gap=gap,
        tests_passed=tests_passed,
        pytest_text=pytest_text,
        ruff_ok=ruff_ok,
        ruff_text=ruff_text,
    )
    detail = detail or "; ".join(verdict.requested_changes)
    owned = {path for path in create_files if path.endswith(".py")}
    seeded = {path for path in prior_files if path.endswith(".py")}
    hint = seeded_call_hint(pytest_text, seeded, owned) if pytest_text else ""
    if hint:
        detail = f"{hint}\n{detail}".strip()
    signature = failure_signature(pytest_text or detail)
    previous = failure_signature(failure)
    if signature and signature == previous:
        detail = ("Your previous fix did not change the outcome. Try a different approach.\n" + detail).strip()
    if not verdict.approved:
        verdict.requested_changes = [line for line in detail.splitlines() if line.strip()][:20]
        _artifact(out_dir, "tess.json", verdict.model_dump_json(indent=2))
        lessons.append_failure(spec.id, iteration, detail or action)
    failed_text = pytest_text if pytest_text and not tests_passed else detail
    return written, detail, route, tests_passed, verdict.approved, stop_signature(failed_text)


def _current_sources(workspace: Path, create_files: list[str], limit: int = 24_000) -> str:
    """Files this spec owns, so a retry does not resend the design or the lock.

    Retries send search/replace edits, so Dev needs the whole file to quote from.
    """
    chunks: list[str] = []
    for relative in create_files:
        path = workspace / relative
        if not path.is_file():
            continue
        body = path.read_text(encoding="utf-8")
        if len(body) > limit:
            body = body[:limit] + "\n…(trimmed)"
        chunks.append(f"### {relative}\n{body}")
    return "\n\n".join(chunks)


def _visible_tests(reference: Path, scenario: Scenario) -> str:
    """The spec's tests in full, plus the shared fixtures. Only used with ``--show-tests``."""
    relatives = list(scenario.tests)
    if "tests/conftest.py" not in relatives:
        relatives.append("tests/conftest.py")
    chunks: list[str] = []
    for relative in relatives:
        path = reference / relative
        if path.is_file():
            chunks.append(f"### {relative}\n" + path.read_text(encoding="utf-8"))
    if not chunks:
        return ""
    return "## Tests this spec must pass\n" + "\n\n".join(chunks)


async def _pytest(
    client: WorkspaceClient,
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    iteration: int,
) -> tuple[str, bool, GuardrailDecision]:
    argv = [sys.executable, "-m", "pytest", "-q", "--tb=long"]
    command = check_command(policy, argv)
    command.iteration = iteration
    tracer.event("guardrail", command.name, ok=command.allowed, iteration=iteration, detail=command.model_dump())
    _log(command)
    if not command.allowed:
        return f"command denied: {command.reason}", False, command
    report_text = await _tool(client, tracer, budget, "run_tests", {}, iteration)
    report = json.loads(report_text)
    passed = bool(report.get("passed"))
    output = str(report.get("output", ""))
    gate = check_tests_required(passed=passed, iteration=iteration)
    tracer.event("guardrail", gate.name, ok=gate.allowed, iteration=iteration, detail=gate.model_dump())
    _log(gate)
    return output, passed, command


async def _dex_and_leo(
    spec: SpecDoc,
    scenario: Scenario,
    skills: dict[str, Skill],
    providers: dict[str, LLMProvider],
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    client: WorkspaceClient,
    decisions: list[GuardrailDecision],
    cap: int,
    written: int,
    tests_passed: bool,
    out_dir: Path,
    live: bool = False,
) -> str:
    del scenario, decisions
    system, user = dex_prompt(spec, skills["dex"], tests_passed)
    call = await _ask(
        providers["dex"],
        tracer,
        budget,
        role="dex",
        system=system,
        user=user,
        scenario=spec.id,
        iteration=0,
        model=DeployDoc,
        cap=output_cap("dex", cap),
    )
    deploy = call.parsed
    if not isinstance(deploy, DeployDoc):
        raise TypeError("dex did not return a deploy plan")
    _artifact(out_dir, "dex.json", deploy.model_dump_json(indent=2))
    if deploy.ddl.strip():
        written = await _put(
            client,
            tracer,
            budget,
            policy,
            workspace,
            f"sql/{spec.id}.sql",
            deploy.ddl if deploy.ddl.endswith("\n") else deploy.ddl + "\n",
            0,
            written,
        )
    version = (deploy.version or "0.1.0").strip() + "\n"
    written = await _put(client, tracer, budget, policy, workspace, "VERSION", version, 0, written)
    _emit(
        tracer,
        call,
        "dex",
        f"deploy plan written, branch {deploy.branch or 'flowsmith/northwind'}, version {version.strip()}",
        ok=True,
        iteration=0,
        inputs=["tess verdict"],
        outputs=[f"sql/{spec.id}.sql", "VERSION"],
    )
    prod_path = workspace / "prod" / f"{spec.id}.duckdb"
    probe_ok = True
    probe_error = ""
    try:
        _open_prod(prod_path)
    except (duckdb.Error, OSError) as exc:
        probe_ok = False
        probe_error = str(exc)
    first = ""
    second = ""
    row_count = 0
    try:
        first = await _tool(client, tracer, budget, "query_sql", {"sql": spec.sample_sql}, 0)
        second = await _tool(client, tracer, budget, "query_sql", {"sql": spec.sample_sql}, 0)
        row_count = _row_count(first)
    except ToolError as exc:
        probe_ok = False
        probe_error = str(exc)
    idempotent = bool(first) and first == second
    skill_note = ""
    if live:
        skill_note = _prod_skills(spec, workspace, tracer, policy)
        if skill_note.startswith("skill error"):
            probe_ok = False
            probe_error = skill_note
    ready = tests_passed and probe_ok and idempotent
    evidence = (
        f"Tess approved: {tests_passed}\n"
        f"Prod db: {prod_path.as_posix()}\n"
        f"Prod open: {probe_ok}\n"
        f"Source row count: {row_count}\n"
        f"Re-read matched: {idempotent}\n"
        f"Probe error: {probe_error or '(none)'}\n"
        f"Skills: {skill_note or '(catalog skills run only for staging_ingest; the checks above are complete)'}"
    )
    system, user = leo_prompt(spec, skills["leo"], evidence)
    leo_call = await _ask(
        providers["leo"],
        tracer,
        budget,
        role="leo",
        system=system,
        user=user,
        scenario=spec.id,
        iteration=0,
        model=LaunchDoc,
        cap=output_cap("leo", cap),
        hints={"ready": ready, "row_count": row_count, "idempotent": idempotent},
    )
    launch = leo_call.parsed
    if not isinstance(launch, LaunchDoc):
        raise TypeError("leo did not return a launch report")
    # The decision follows the harness evidence. Leo cannot block a launch the
    # checks support (catalog skills run only for staging, so "skills not run"
    # is not a failure); a dissent is kept in the report as advisory.
    if ready and launch.decision != "go":
        launch.checklist = [*launch.checklist, f"Leo advisory (not blocking): {launch.summary}"[:500]]
        launch.summary = "Go: Tess's tests passed, the prod file opened, and the source re-read matched."
    launch.decision = "go" if ready else "no-go"
    launch.row_count = row_count
    launch.idempotent = idempotent
    launch.dq_ok = tests_passed and ready
    report = render_launch(launch, spec.id, prod_path.as_posix())
    _artifact(out_dir, "launch_report.md", report)
    await _put(client, tracer, budget, policy, workspace, "launch_report.md", report, 0, written)
    decision = "go" if launch.decision == "go" else "no-go"
    _emit(
        tracer,
        leo_call,
        "leo",
        f"{decision}, source rows {row_count}, idempotent {'yes' if idempotent else 'no'}",
        ok=decision == "go",
        iteration=0,
        inputs=["tess verdict", "prod duckdb", "sample sql"],
        outputs=["launch_report.md"],
    )
    return "approved" if decision == "go" else "no-go"
