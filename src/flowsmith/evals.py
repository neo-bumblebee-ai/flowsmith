"""Run the Northwind specs in order and summarize the real results."""

from __future__ import annotations

import asyncio
import contextvars
import json
import shutil
import sys
import threading
from pathlib import Path

import yaml

from flowsmith.catalog import SCENARIOS
from flowsmith.grade import grade_artifacts
from flowsmith.guardrails import check_approval
from flowsmith.lessons import Lessons
from flowsmith.live import live_policy, run_spec_live, seed_missing_dependencies
from flowsmith.loop import copy_skeleton, run_spec
from flowsmith.models import SpecDoc, SpecReport
from flowsmith.policy import Policy
from flowsmith.providers import LLMProvider
from flowsmith.publish import changed_paths, commit_spec, init_baseline, render_pr
from flowsmith.schedule import plan_waves, spec_dependencies
from flowsmith.skills import load_skills
from flowsmith.tracing import Tracer

_BRANCH = "flowsmith/northwind"


def filter_spec_paths(
    spec_paths: list[Path],
    *,
    only: str | None = None,
    failed: bool = False,
    results_dir: Path | None = None,
) -> list[Path]:
    """Keep specs named by ``--only`` and, when asked, specs that failed last time.

    Spec order stays the directory order. ``--jobs`` then runs that shorter list.
    """
    selected = list(spec_paths)
    if only:
        wanted = [item.strip() for item in only.split(",") if item.strip()]
        known = {load_spec(path).id for path in spec_paths}
        missing = [item for item in wanted if item not in known]
        if missing:
            raise ValueError(f"unknown spec ids: {', '.join(missing)}")
        wanted_set = set(wanted)
        selected = [path for path in selected if load_spec(path).id in wanted_set]
    if failed:
        if results_dir is None:
            raise FileNotFoundError("no results directory for --failed")
        failed_ids = set(failed_spec_ids(results_dir))
        selected = [path for path in selected if load_spec(path).id in failed_ids]
    return selected


def failed_spec_ids(results_dir: Path) -> list[str]:
    """Spec ids that did not pass in the newest results file under ``results_dir``."""
    latest = latest_results_file(results_dir)
    data = json.loads(latest.read_text(encoding="utf-8"))
    specs = data.get("specs") if isinstance(data, dict) else None
    if not isinstance(specs, list):
        raise ValueError(f"{latest} has no specs list")
    failed: list[str] = []
    for item in specs:
        if isinstance(item, dict) and item.get("id") and not item.get("passed"):
            failed.append(str(item["id"]))
    return failed


def latest_results_file(results_dir: Path) -> Path:
    """Newest JSON in the eval directory that records a specs list."""
    if not results_dir.is_dir():
        raise FileNotFoundError(f"no eval results in {results_dir}")
    candidates = [path for path in results_dir.glob("*.json") if _has_spec_list(path)]
    if not candidates:
        raise FileNotFoundError(f"no eval results in {results_dir}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _has_spec_list(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    specs = data.get("specs") if isinstance(data, dict) else None
    return isinstance(specs, list)


def load_spec(path: Path) -> SpecDoc:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError(f"{path} is missing front matter")
    _, raw, body = text.split("---", 2)
    meta = yaml.safe_load(raw) or {}
    spec_id = str(meta["id"])
    if spec_id not in SCENARIOS:
        raise ValueError(f"{spec_id} is not a bundled scenario")
    return SpecDoc(
        id=spec_id,
        title=str(meta.get("title") or SCENARIOS[spec_id].title),
        skills=list(meta.get("skills") or SCENARIOS[spec_id].skills),
        sample_sql=str(meta.get("sample_sql") or SCENARIOS[spec_id].sample_sql),
        body=body.strip(),
        path=str(path),
    )


def live_summary(reports: list[SpecReport], provider_name: str, model: str) -> dict[str, object]:
    """Per-spec record of one live run. This is not the checked-in mock snapshot."""
    passed = sum(1 for report in reports if report.passed)
    return {
        "provider": provider_name,
        "model": model,
        "mode": "live",
        "note": "Written by flowsmith eval --live. Copy to docs/live/ to check a measured run in.",
        "pass_rate": f"{passed}/{len(reports)}",
        "total_cost_usd": round(sum(report.cost_usd for report in reports), 6),
        "specs": [
            {
                "id": report.id,
                "passed": report.passed,
                "provider": report.provider or provider_name,
                "model": report.model or model,
                "role_models": report.role_models,
                "iterations": report.iterations,
                "dev_attempts": report.dev_attempts,
                "tests_visible": report.tests_visible,
                "steps": report.steps,
                "tokens": report.tokens,
                "input_tokens": report.input_tokens,
                "output_tokens": report.output_tokens,
                "cached_input_tokens": report.cached_input_tokens,
                "cache_write_tokens": report.cache_write_tokens,
                "uncached_input_tokens": max(
                    0, report.input_tokens - report.cached_input_tokens - report.cache_write_tokens
                ),
                "cost_usd": report.cost_usd,
                "wall_time_s": report.wall_time_s,
                "stop_reason": report.stop_reason,
                "stopped_role": report.stopped_role,
                "grade": report.grade_summary,
            }
            for report in reports
        ],
    }


def compare_results(first: dict[str, object], second: dict[str, object], labels: tuple[str, str]) -> str:
    """Pass rate and cost per spec for two live results files, side by side."""

    def rows(data: dict[str, object]) -> dict[str, dict[str, object]]:
        specs = data.get("specs")
        if not isinstance(specs, list):
            raise ValueError("results file has no specs list")
        return {str(item["id"]): item for item in specs if isinstance(item, dict) and item.get("id")}

    def who(data: dict[str, object]) -> str:
        return f"{data.get('provider', '?')}/{data.get('model', '?')}"

    def cell(row: dict[str, object] | None) -> tuple[str, str, str]:
        if row is None:
            return "-", "-", "-"
        stop = str(row.get("stop_reason") or "")
        result = "cached" if stop == "cached_pass" else ("pass" if row.get("passed") else "fail")
        return result, f"{float(row.get('cost_usd') or 0.0):.4f}", str(row.get("wall_time_s", "-"))

    left, right = rows(first), rows(second)
    order = list(left) + [spec for spec in right if spec not in left]
    lines = [
        f"A: {labels[0]}  ({who(first)})",
        f"B: {labels[1]}  ({who(second)})",
        "",
        "spec | A result | A cost_usd | A wall_s | B result | B cost_usd | B wall_s",
    ]
    for spec in order:
        a, b = cell(left.get(spec)), cell(right.get(spec))
        lines.append(f"{spec} | {a[0]} | {a[1]} | {a[2]} | {b[0]} | {b[1]} | {b[2]}")

    def totals(data: dict[str, dict[str, object]]) -> tuple[str, float, str]:
        passed = sum(1 for row in data.values() if row.get("passed"))
        cost = sum(float(row.get("cost_usd") or 0.0) for row in data.values())
        per_pass = f"{cost / passed:.4f}" if passed else "-"
        return f"{passed}/{len(data)}", cost, per_pass

    ta, tb = totals(left), totals(right)
    lines.append(f"pass rate | {ta[0]} | | | {tb[0]} | |")
    lines.append(f"total cost_usd | {ta[1]:.4f} | | | {tb[1]:.4f} | |")
    lines.append(f"cost per pass | {ta[2]} | | | {tb[2]} | |")
    return "\n".join(lines)


def stable_summary(reports: list[SpecReport]) -> dict[str, object]:
    """Fields that a fresh mock run must reproduce. Timings are excluded."""
    passed = sum(1 for report in reports if report.passed)
    iterations = [report.iterations for report in reports]
    return {
        "provider": "mock",
        "pass_count": passed,
        "spec_count": len(reports),
        "pass_rate": f"{passed}/{len(reports)}",
        "total_iterations": sum(iterations),
        "mean_iterations": round(sum(iterations) / len(reports), 2) if reports else 0,
        "total_steps": sum(report.steps for report in reports),
        "total_cost_usd": round(sum(report.cost_usd for report in reports), 6),
        "specs": [
            {
                "id": report.id,
                "passed": report.passed,
                "iterations": report.iterations,
                "steps": report.steps,
                "cost_usd": report.cost_usd,
                "stop_reason": report.stop_reason,
            }
            for report in reports
        ],
    }


async def run_sequence(
    spec_paths: list[Path],
    *,
    target: Path,
    out_dir: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills_dir: Path,
    lessons_seed: Path,
    project_root: Path,
    approve: bool,
    open_pr: bool,
    live: bool = False,
    max_output_tokens: int = 4096,
    max_tokens: int | None = None,
    max_cost_usd: float | None = None,
    role_providers: dict[str, LLMProvider] | None = None,
    dev_playbook: bool = False,
    jobs: int = 1,
    grade: bool = False,
    max_dev_attempts: int = 3,
    review: bool = False,
    show_tests: bool = False,
    waves: bool = False,
) -> tuple[list[SpecReport], Path]:
    """Run specs on one workspace in filename order, or side by side.

    ``jobs`` above one gives each spec its own workspace with reference modules for
    everything it needs. ``waves`` keeps one shared workspace and runs specs that do
    not need each other at the same time, at most ``jobs`` at once.
    """
    from flowsmith.team import ensure_dev_limit

    ensure_dev_limit()
    if waves:
        return await _run_waves(
            spec_paths,
            target=target,
            out_dir=out_dir,
            policy=policy,
            policy_path=policy_path,
            provider=provider,
            skills_dir=skills_dir,
            lessons_seed=lessons_seed,
            project_root=project_root,
            approve=approve,
            open_pr=open_pr,
            live=live,
            max_output_tokens=max_output_tokens,
            max_tokens=max_tokens,
            max_cost_usd=max_cost_usd,
            role_providers=role_providers,
            dev_playbook=dev_playbook,
            jobs=jobs,
            grade=grade,
            max_dev_attempts=max_dev_attempts,
            review=review,
            show_tests=show_tests,
        )
    if jobs > 1:
        return await _run_parallel(
            spec_paths,
            target=target,
            out_dir=out_dir,
            policy=policy,
            policy_path=policy_path,
            provider=provider,
            skills_dir=skills_dir,
            lessons_seed=lessons_seed,
            project_root=project_root,
            approve=approve,
            open_pr=open_pr,
            live=live,
            max_output_tokens=max_output_tokens,
            max_tokens=max_tokens,
            max_cost_usd=max_cost_usd,
            role_providers=role_providers,
            dev_playbook=dev_playbook,
            jobs=jobs,
            grade=grade,
            max_dev_attempts=max_dev_attempts,
            review=review,
            show_tests=show_tests,
        )
    workspace = out_dir / "workspace"
    copy_skeleton(target, workspace)
    init_baseline(workspace)
    seed = lessons_seed.read_text(encoding="utf-8") if lessons_seed.exists() else "# Lessons\n"
    lessons = Lessons(out_dir / "lessons.md", seed)
    reports: list[SpecReport] = []
    decisions = []
    branch = _BRANCH
    active_policy = live_policy(policy, max_tokens=max_tokens, max_cost_usd=max_cost_usd) if live else policy
    planned = {load_spec(path).id for path in spec_paths}
    reference = project_root / "examples" / "northwind"
    for path in spec_paths:
        spec = load_spec(path)
        if live:
            seed_missing_dependencies(workspace, reference, spec.id, planned)
            loaded = load_skills(skills_dir, spec.skills)
            report, spec_decisions = await run_spec_live(
                spec,
                workspace=workspace,
                policy=active_policy,
                policy_path=policy_path,
                provider=provider,
                skills=loaded,
                lessons=lessons,
                out_dir=out_dir / spec.id,
                reference=reference,
                max_output_tokens=max_output_tokens,
                role_providers=role_providers,
                dev_playbook=dev_playbook,
                max_dev_attempts=max_dev_attempts,
                review=review,
                show_tests=show_tests,
            )
        else:
            report, spec_decisions = await run_spec(
                spec,
                workspace=workspace,
                policy=policy,
                policy_path=policy_path,
                provider=provider,
                skills_dir=skills_dir,
                lessons=lessons,
                out_dir=out_dir / spec.id,
                project_root=project_root,
                dev_playbook=dev_playbook,
                max_dev_attempts=max_dev_attempts,
                review=review,
            )
        reports.append(report)
        decisions.extend(spec_decisions)
        if report.passed:
            commit_spec(workspace, branch, spec.id, SCENARIOS[spec.id].summary)
        else:
            break
        if grade:
            report.grade_summary = _grade_spec(spec.id, out_dir / spec.id / "artifacts" / "dev", project_root)
            promote_graded_pass(report)
    return _finish(reports, decisions, out_dir=out_dir, policy=policy, approve=approve, open_pr=open_pr)


_SPEC_NAME: contextvars.ContextVar[str] = contextvars.ContextVar("flowsmith_spec_name", default="")


class _PrefixStdout:
    """Prefix each complete line with the spec id of the current task."""

    def __init__(self, underlying: object) -> None:
        self.underlying = underlying
        self._lock = threading.Lock()
        self._buffers: dict[str, str] = {}

    def write(self, text: str) -> int:
        spec = _SPEC_NAME.get()
        with self._lock:
            if not spec:
                self.underlying.write(text)  # type: ignore[attr-defined]
                self.underlying.flush()  # type: ignore[attr-defined]
                return len(text)
            buf = self._buffers.get(spec, "") + text
            parts = buf.split("\n")
            self._buffers[spec] = parts[-1]
            for line in parts[:-1]:
                self.underlying.write(f"[{spec}] {line}\n")  # type: ignore[attr-defined]
            self.underlying.flush()  # type: ignore[attr-defined]
        return len(text)

    def flush(self) -> None:
        spec = _SPEC_NAME.get()
        with self._lock:
            pending = self._buffers.get(spec, "")
            if spec and pending:
                self.underlying.write(f"[{spec}] {pending}\n")  # type: ignore[attr-defined]
                self._buffers[spec] = ""
            self.underlying.flush()  # type: ignore[attr-defined]

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name: str) -> object:
        return getattr(self.underlying, name)


def _denied_excerpt(path: Path) -> str:
    if not path.is_file():
        return "(none)"
    text = path.read_text(encoding="utf-8").strip()
    return text or "(none)"


def _dev_file_excerpt(dev_root: Path, limit: int = 300) -> str:
    """Dev's final files for a failing spec, each truncated to ``limit`` lines."""
    if not dev_root.is_dir():
        return "(no Dev files)"
    parts: list[str] = []
    for path in sorted(item for item in dev_root.rglob("*") if item.is_file() and item.suffix == ".py"):
        relative = path.relative_to(dev_root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        body = "\n".join(lines[:limit])
        if len(lines) > limit:
            body += "\n…(trimmed)"
        parts.append(f"### {relative}\n{body}")
    return "\n\n".join(parts) if parts else "(no Dev files)"


def write_failure_digest(out_dir: Path, reports: list[SpecReport]) -> Path:
    """One file with the last pytest output and grade for every spec that failed."""
    chunks: list[str] = []
    for report in reports:
        grade_path = out_dir / report.id / "artifacts" / "dev" / "grade.txt"
        pytest_path = out_dir / report.id / "artifacts" / "pytest.txt"
        grade = grade_path.read_text(encoding="utf-8") if grade_path.is_file() else report.grade_summary
        pytest_text = pytest_path.read_text(encoding="utf-8") if pytest_path.is_file() else ""
        grade_failed = bool(grade) and "0 failed" not in grade and "failed" in grade
        if report.passed and not grade_failed:
            continue
        chunks.append(
            "\n".join(
                [
                    f"## {report.id}",
                    f"result: {'pass' if report.passed else 'fail'}",
                    f"stop: {report.stop_reason}",
                    f"iterations: {report.iterations}",
                    "",
                    "### grade",
                    grade.strip() or "(no grade)",
                    "",
                    "### pytest",
                    pytest_text.strip() or "(no pytest output)",
                    "",
                    "### write denied",
                    _denied_excerpt(out_dir / report.id / "artifacts" / "write-denied.txt"),
                    "",
                    "### dev files",
                    _dev_file_excerpt(out_dir / report.id / "artifacts" / "dev"),
                ]
            )
        )
    text = "\n\n".join(chunks).strip() + "\n" if chunks else "No failing specs.\n"
    path = out_dir / "failures.txt"
    path.write_text(text, encoding="utf-8")
    return path


def grade_is_clean(summary: str) -> bool:
    """True when the hidden grade ran tests and none failed."""
    text = summary.strip()
    if not text or "passed" not in text or "0 failed" not in text:
        return False
    return not text.startswith("0 passed")


def promote_graded_pass(report: SpecReport) -> None:
    """Tess's pytest pass plus a clean hidden grade overrides a later no-go or note."""
    if report.passed or not report.tests_passed:
        return
    if not grade_is_clean(report.grade_summary):
        return
    previous = report.stop_reason
    report.passed = True
    if previous != "approved":
        report.stop_reason = f"approved: grade passed over {previous}"


def format_run_table(reports: list[SpecReport]) -> str:
    """Final live table: model, tokens, cost, wall time, and the stop reason per spec."""
    graded = any(report.grade_summary for report in reports)
    header = "spec | result | model | dev_attempts | tokens_in | tokens_out | cached | cost_usd | wall_s | stop_reason"
    if graded:
        header += " | grade"
    lines = [header]
    for report in reports:
        result = "pass" if report.passed else "fail"
        if report.stop_reason == "cached_pass":
            result = "cached"
        model = f"{report.provider}/{report.model}" if report.provider else "-"
        line = (
            f"{report.id} | {result} | {model} | {report.dev_attempts} | {report.input_tokens} | "
            f"{report.output_tokens} | {report.cached_input_tokens} | {report.cost_usd:.4f} | "
            f"{report.wall_time_s} | {report.stop_reason}"
        )
        if graded:
            line += f" | {report.grade_summary or '-'}"
        lines.append(line)
    return "\n".join(lines)


def _finish(
    reports: list[SpecReport],
    decisions: list,
    *,
    out_dir: Path,
    policy: Policy,
    approve: bool,
    open_pr: bool,
) -> tuple[list[SpecReport], Path]:
    """Write the PR markdown, summary, approval trace and failure digest for a run."""
    approval = check_approval(required=policy.require_human_approval, approved=approve, open_pr=open_pr)
    pr_status = "ready" if approval.allowed else "pending_approval"
    for report in reports:
        report.pr_status = pr_status
    body = render_pr(
        title="Northwind Assurance warehouse",
        reports=reports,
        decisions=decisions[-12:],
        approval=approval,
        branch=_BRANCH,
    )
    pr_path = out_dir / "pr.md"
    pr_path.write_text(body, encoding="utf-8")
    summary = stable_summary(reports)
    summary["pr_path"] = str(pr_path)
    summary["pr_status"] = pr_status
    summary["approval_reason"] = approval.reason
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    Tracer(out_dir / "sequence.jsonl", "sequence").event(
        "guardrail",
        approval.name,
        ok=approval.allowed,
        detail=approval.model_dump(),
    )
    write_failure_digest(out_dir, reports)
    return reports, pr_path


def _error_report(spec: SpecDoc, exc: Exception, out_dir: Path, live: bool) -> SpecReport:
    print(f"pipeline: stopped at error ({type(exc).__name__}: {exc})", flush=True)
    return SpecReport(
        id=spec.id,
        title=spec.title,
        passed=False,
        iterations=0,
        steps=0,
        cost_usd=0.0,
        tokens=0,
        wall_time_s=0.0,
        stop_reason=f"error: {type(exc).__name__}: {exc}",
        tests_passed=False,
        review_approved=False,
        trace_path=str(out_dir / spec.id / "trace.jsonl"),
        pr_status="pending",
        mode="live" if live else "replay",
        stopped_role="",
    )


def _grade_spec(spec_id: str, artifacts: Path, project_root: Path) -> str:
    passed, failed, _output = grade_artifacts(spec_id, artifacts, project_root)
    summary = f"{passed} passed, {failed} failed"
    print(f"grade: {summary}", flush=True)
    return summary


async def _run_parallel(
    spec_paths: list[Path],
    *,
    target: Path,
    out_dir: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills_dir: Path,
    lessons_seed: Path,
    project_root: Path,
    approve: bool,
    open_pr: bool,
    live: bool,
    max_output_tokens: int,
    max_tokens: int | None,
    max_cost_usd: float | None,
    role_providers: dict[str, LLMProvider] | None,
    dev_playbook: bool,
    jobs: int,
    grade: bool,
    max_dev_attempts: int = 3,
    review: bool = False,
    show_tests: bool = False,
) -> tuple[list[SpecReport], Path]:
    """Run specs at the same time. Each spec has its own workspace and run directory."""
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = lessons_seed.read_text(encoding="utf-8") if lessons_seed.exists() else "# Lessons\n"
    active_policy = live_policy(policy, max_tokens=max_tokens, max_cost_usd=max_cost_usd) if live else policy
    reference = project_root / "examples" / "northwind"
    semaphore = asyncio.Semaphore(max(1, jobs))
    previous = sys.stdout
    sys.stdout = _PrefixStdout(previous)  # type: ignore[assignment]

    async def _one(path: Path) -> tuple[SpecReport, list]:
        spec = load_spec(path)
        token = _SPEC_NAME.set(spec.id)
        try:
            async with semaphore:
                workspace = out_dir / spec.id / "workspace"
                copy_skeleton(target, workspace)
                init_baseline(workspace)
                seed_missing_dependencies(workspace, reference, spec.id, set())
                lessons = Lessons(out_dir / spec.id / "lessons.md", seed)
                if live:
                    report, spec_decisions = await run_spec_live(
                        spec,
                        workspace=workspace,
                        policy=active_policy,
                        policy_path=policy_path,
                        provider=provider,
                        skills=load_skills(skills_dir, spec.skills),
                        lessons=lessons,
                        out_dir=out_dir / spec.id,
                        reference=reference,
                        max_output_tokens=max_output_tokens,
                        role_providers=role_providers,
                        dev_playbook=dev_playbook,
                        max_dev_attempts=max_dev_attempts,
                        review=review,
                        show_tests=show_tests,
                    )
                else:
                    report, spec_decisions = await run_spec(
                        spec,
                        workspace=workspace,
                        policy=policy,
                        policy_path=policy_path,
                        provider=provider,
                        skills_dir=skills_dir,
                        lessons=lessons,
                        out_dir=out_dir / spec.id,
                        project_root=project_root,
                        dev_playbook=dev_playbook,
                        max_dev_attempts=max_dev_attempts,
                        review=review,
                    )
                if report.passed:
                    commit_spec(workspace, _BRANCH, spec.id, SCENARIOS[spec.id].summary)
                if grade:
                    report.grade_summary = _grade_spec(spec.id, out_dir / spec.id / "artifacts" / "dev", project_root)
                    promote_graded_pass(report)
                return report, spec_decisions
        except Exception as exc:
            return _error_report(spec, exc, out_dir, live), []
        finally:
            _SPEC_NAME.reset(token)

    try:
        packed = await asyncio.gather(*[_one(path) for path in spec_paths])
    finally:
        sys.stdout.flush()
        sys.stdout = previous
    reports = [item[0] for item in packed]
    decisions = [decision for item in packed for decision in item[1]]
    return _finish(reports, decisions, out_dir=out_dir, policy=policy, approve=approve, open_pr=open_pr)


async def _run_waves(
    spec_paths: list[Path],
    *,
    target: Path,
    out_dir: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills_dir: Path,
    lessons_seed: Path,
    project_root: Path,
    approve: bool,
    open_pr: bool,
    live: bool,
    max_output_tokens: int,
    max_tokens: int | None,
    max_cost_usd: float | None,
    role_providers: dict[str, LLMProvider] | None,
    dev_playbook: bool,
    jobs: int,
    grade: bool,
    max_dev_attempts: int = 3,
    review: bool = False,
    show_tests: bool = False,
) -> tuple[list[SpecReport], Path]:
    """Run specs on one warehouse, wave by wave, with the specs of a wave side by side.

    Each spec in a wave builds on its own copy of the shared workspace as the earlier
    waves left it. When the wave ends, the files each passing spec changed are copied
    back and committed, one commit per spec in filename order. A failure ends the run
    after its wave, as a failure ends the plain sequence. Two specs in a wave that
    change one file differently both fail rather than one silently winning; the
    handoff notes every spec rewrites are the exception (``HANDOFF_FILES``).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = {spec.id: spec for spec in (load_spec(path) for path in spec_paths)}
    order = list(specs)
    reference = project_root / "examples" / "northwind"
    schedule = plan_waves(order, spec_dependencies(reference))
    for number, wave in enumerate(schedule, start=1):
        print(f"wave {number}/{len(schedule)}: {', '.join(wave)}", flush=True)
    workspace = out_dir / "workspace"
    copy_skeleton(target, workspace)
    init_baseline(workspace)
    seed = lessons_seed.read_text(encoding="utf-8") if lessons_seed.exists() else "# Lessons\n"
    lessons = Lessons(out_dir / "lessons.md", seed)
    active_policy = live_policy(policy, max_tokens=max_tokens, max_cost_usd=max_cost_usd) if live else policy
    planned = set(order)
    semaphore = asyncio.Semaphore(max(1, jobs))
    reports: list[SpecReport] = []
    decisions: list = []

    async def _one(spec: SpecDoc) -> tuple[SpecReport, list, list[str]]:
        token = _SPEC_NAME.set(spec.id)
        try:
            async with semaphore:
                own = out_dir / spec.id / "workspace"
                if own.exists():
                    shutil.rmtree(own)
                shutil.copytree(workspace, own)
                _hide_later_specs(spec.id, own)
                if live:
                    report, spec_decisions = await run_spec_live(
                        spec,
                        workspace=own,
                        policy=active_policy,
                        policy_path=policy_path,
                        provider=provider,
                        skills=load_skills(skills_dir, spec.skills),
                        lessons=lessons,
                        out_dir=out_dir / spec.id,
                        reference=reference,
                        max_output_tokens=max_output_tokens,
                        role_providers=role_providers,
                        dev_playbook=dev_playbook,
                        max_dev_attempts=max_dev_attempts,
                        review=review,
                        show_tests=show_tests,
                    )
                else:
                    report, spec_decisions = await run_spec(
                        spec,
                        workspace=own,
                        policy=policy,
                        policy_path=policy_path,
                        provider=provider,
                        skills_dir=skills_dir,
                        lessons=lessons,
                        out_dir=out_dir / spec.id,
                        project_root=project_root,
                        dev_playbook=dev_playbook,
                        max_dev_attempts=max_dev_attempts,
                        review=review,
                    )
                return report, spec_decisions, _own_changes(spec.id, own, planned) if report.passed else []
        except Exception as exc:
            return _error_report(spec, exc, out_dir, live), [], []
        finally:
            _SPEC_NAME.reset(token)

    previous = sys.stdout
    sys.stdout = _PrefixStdout(previous)  # type: ignore[assignment]
    try:
        for wave in schedule:
            if live:
                for spec_id in wave:
                    seed_missing_dependencies(workspace, reference, spec_id, planned)
            packed = await asyncio.gather(*[_one(specs[spec_id]) for spec_id in wave])
            _mark_clashes(wave, packed, out_dir)
            for spec_id, (report, spec_decisions, changed) in zip(wave, packed, strict=True):
                reports.append(report)
                decisions.extend(spec_decisions)
                if not report.passed:
                    continue
                _copy_changes(out_dir / spec_id / "workspace", workspace, changed)
                commit_spec(workspace, _BRANCH, spec_id, SCENARIOS[spec_id].summary)
                if grade:
                    token = _SPEC_NAME.set(spec_id)
                    try:
                        report.grade_summary = _grade_spec(
                            spec_id, out_dir / spec_id / "artifacts" / "dev", project_root
                        )
                    finally:
                        _SPEC_NAME.reset(token)
                    promote_graded_pass(report)
            if not all(report.passed for report, _d, _c in packed):
                break
    finally:
        sys.stdout.flush()
        sys.stdout = previous
    reports.sort(key=lambda report: order.index(report.id))
    return _finish(reports, decisions, out_dir=out_dir, policy=policy, approve=approve, open_pr=open_pr)


# The team's handoff notes. Every spec writes them fresh, so they are not a clash.
# The copy left in the shared workspace is the last committed spec's.
HANDOFF_FILES = frozenset({"requirements.md", "design.md", "contract.yaml", "launch_report.md"})


def _owned_paths(spec_id: str) -> tuple[str, ...]:
    scenario = SCENARIOS[spec_id]
    return (*scenario.files, *scenario.tests)


def _hide_later_specs(spec_id: str, workspace: Path) -> None:
    """Remove the files of specs later in filename order, as the plain sequence never has them.

    A later spec can run in an earlier wave. Without this, its modules and tests would
    sit in this spec's workspace and run in this spec's test suite.
    """
    order = list(SCENARIOS)
    for later in order[order.index(spec_id) + 1 :]:
        for relative in _owned_paths(later):
            path = workspace / relative
            if path.is_file():
                path.unlink()


def _own_changes(spec_id: str, workspace: Path, planned: set[str]) -> list[str]:
    """Changed paths a spec may hand to the shared workspace.

    The harness seeds reference copies of every earlier spec's modules and tests (in
    filename order) into a spec's workspace. Copies for a spec in this run never go
    back: that spec may not have run yet and would find its own reference module and
    hidden tests on disk. Copies for a spec outside the run do go back, as the plain
    sequence commits them too. Removals of other specs' files never go back.
    """
    keep: list[str] = []
    owners = {relative: other for other in SCENARIOS for relative in _owned_paths(other)}
    for relative in changed_paths(workspace):
        owner = owners.get(relative)
        if owner is None or owner == spec_id:
            keep.append(relative)
        elif owner not in planned and (workspace / relative).is_file():
            keep.append(relative)
    return keep


def _mark_clashes(wave: list[str], packed: list[tuple[SpecReport, list, list[str]]], out_dir: Path) -> None:
    """Fail both specs when two passing specs in a wave change one file differently."""
    written: dict[str, tuple[str, bytes | None]] = {}
    clashes: dict[str, str] = {}
    for spec_id, (report, _decisions, changed) in zip(wave, packed, strict=True):
        if not report.passed:
            continue
        for relative in changed:
            if relative in HANDOFF_FILES:
                continue
            source = out_dir / spec_id / "workspace" / relative
            content = source.read_bytes() if source.is_file() else None
            if relative in written and written[relative][1] != content:
                other = written[relative][0]
                clashes[spec_id] = f"{relative} also changed by {other}"
                clashes.setdefault(other, f"{relative} also changed by {spec_id}")
            written.setdefault(relative, (spec_id, content))
    for spec_id, (report, _decisions, _changed) in zip(wave, packed, strict=True):
        if spec_id in clashes:
            report.passed = False
            report.stop_reason = f"conflict: {clashes[spec_id]}"
            print(f"[{spec_id}] wave: {report.stop_reason}", flush=True)


def _copy_changes(source_root: Path, workspace: Path, changed: list[str]) -> None:
    for relative in changed:
        source, dest = source_root / relative, workspace / relative
        if source.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
        elif dest.is_file():
            dest.unlink()
