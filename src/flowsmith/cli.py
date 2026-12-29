"""FlowSmith command line.

``flowsmith`` and the short alias ``fs`` run the same app.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import typer

from flowsmith import __version__
from flowsmith.autopilot import ProviderStageRunner, load_autopilot_policy, run_autopilot
from flowsmith.catalog import SCENARIOS
from flowsmith.dev_skill import dev_playbook_enabled
from flowsmith.evals import (
    compare_results,
    filter_spec_paths,
    format_run_table,
    live_summary,
    load_spec,
    run_sequence,
    stable_summary,
)
from flowsmith.grade import failure_lines, grade_artifacts
from flowsmith.live import build_token_budget, estimate_live_call
from flowsmith.mcp_client import unwrap_error
from flowsmith.models import SpecReport
from flowsmith.pass_cache import PassCache, cache_key, cache_path, cached_report, harness_hash, role_model_labels
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import LIVE_MAX_OUTPUT_TOKENS, MockProvider, ProviderError, build_provider
from flowsmith.publish import push_and_open
from flowsmith.role_config import (
    ROLES,
    apply_dev_model,
    apply_plan_review,
    apply_role_overrides,
    build_role_providers,
    load_role_config,
    results_filename,
    set_all_roles,
)
from flowsmith.skills import load_skills
from flowsmith.tracing import format_trace, load_trace


def _overwrite_text(path: Path, text: str) -> None:
    """Replace a results file only after a run has finished. A crash leaves the previous file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


app = typer.Typer(
    name="flowsmith",
    help=(
        "FlowSmith turns a data-engineering spec into warehouse code. "
        "Riya, Ava, Dev, Tess, Dex, and Leo share one bounded loop. "
        "The short alias is `fs`."
    ),
    no_args_is_help=True,
    add_completion=False,
)
trace_app = typer.Typer(
    help="Read a JSONL trace written by a FlowSmith run.",
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(trace_app, name="trace")


def _version() -> None:
    typer.echo(f"FlowSmith {__version__}")
    raise typer.Exit()


def _line_buffer() -> None:
    """Flush every line so a tee'd log shows progress while the run is still going."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(line_buffering=True)
        except (OSError, ValueError):
            continue


@app.callback()
def main(
    version: bool = typer.Option(False, "--version", help="Print the FlowSmith version and exit."),
) -> None:
    """Agent harness for data-engineering specs."""
    _line_buffer()
    if version:
        _version()


def _results_dir() -> Path:
    """Where live results JSON lands. FLOWSMITH_RESULTS_DIR overrides docs/ (tests use it)."""
    return Path(os.environ.get("FLOWSMITH_RESULTS_DIR") or "docs")


@app.command()
def run(
    specs: list[Path] = typer.Argument(..., help="Spec markdown files, in dependency order."),
    target: Path = typer.Option(Path("examples/northwind"), help="Project the specs build."),
    out: Path = typer.Option(Path("runs/latest"), help="Directory for traces, the workspace, and pr.md."),
    provider: str = typer.Option("mock", help="mock, claude-code, anthropic, openai, or ollama. mock is offline."),
    model: str | None = typer.Option(None, "--model", help="Model id. Anthropic defaults to claude-opus-5-5."),
    ollama_host: str | None = typer.Option(None, "--ollama-host", help="Ollama host. Default http://localhost:11434."),
    max_output_tokens: int = typer.Option(LIVE_MAX_OUTPUT_TOKENS, help="Max completion tokens for a live Dev call."),
    policy: Path = typer.Option(Path("guardrails.yaml"), help="Guardrail policy."),
    approve: bool = typer.Option(False, "--approve", help="Satisfy the human-approval gate."),
    open_pr: bool = typer.Option(False, "--open-pr", help="Push and open a GitHub pull request."),
) -> None:
    """Run one or more specs. Later specs see the workspace left by earlier ones."""
    root = find_repo_root()
    try:
        reports, pr_path = asyncio.run(
            run_sequence(
                specs,
                target=target if target.is_absolute() else root / target,
                out_dir=out if out.is_absolute() else root / out,
                policy=load_policy(policy if policy.is_absolute() else root / policy),
                policy_path=(policy if policy.is_absolute() else root / policy),
                provider=build_provider(
                    provider,
                    root,
                    model=model,
                    ollama_host=ollama_host,
                    max_output_tokens=max_output_tokens,
                ),
                skills_dir=root / "skills",
                lessons_seed=root / "skills" / "lessons.md",
                project_root=root,
                approve=approve,
                open_pr=open_pr,
                live=provider != "mock",
                max_output_tokens=max_output_tokens,
            )
        )
    except ProviderError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    for report in reports:
        state = "pass" if report.passed else "fail"
        typer.echo(
            f"{report.id}: {state} iterations={report.iterations} "
            f"steps={report.steps} cost={report.cost_usd:.4f} stop={report.stop_reason}"
        )
    typer.echo(f"PR markdown: {pr_path}")
    if open_pr:
        approval_ready = all(item.passed for item in reports) and approve
        if not approval_ready:
            typer.echo("Not opening a GitHub pull request: specs failed or --approve is missing.", err=True)
            raise typer.Exit(2)
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        token = os.environ.get("GITHUB_TOKEN", "")
        if not repo or not token:
            typer.echo("GITHUB_REPOSITORY and GITHUB_TOKEN are required for --open-pr.", err=True)
            raise typer.Exit(2)
        url = push_and_open(
            workspace=(out if out.is_absolute() else root / out) / "workspace",
            branch="flowsmith/northwind",
            title="Northwind Assurance warehouse",
            body=pr_path.read_text(encoding="utf-8"),
            repo=repo,
            token=token,
        )
        typer.echo(f"Opened {url}")
    if not all(item.passed for item in reports):
        raise typer.Exit(1)


@app.command()
def eval(
    specs_dir: Path = typer.Option(Path("specs"), help="Directory of spec markdown files."),
    out: Path = typer.Option(Path("runs/eval"), help="Eval output directory."),
    check: Path | None = typer.Option(None, help="Compare stable metrics to this JSON file."),
    snapshot: Path | None = typer.Option(None, help="Write stable metrics to this JSON file."),
    provider: str = typer.Option(
        "mock",
        help="mock (CI), claude-code (signed-in claude CLI, no key), or anthropic (API key). Sets every role.",
    ),
    spec: str | None = typer.Option(None, "--spec", help="Run one spec id, such as staging_ingest."),
    only: str | None = typer.Option(
        None,
        "--only",
        help="Comma-separated spec ids, such as credit_and_snapshots,data_quality.",
    ),
    failed: bool = typer.Option(
        False,
        "--failed",
        help="Rerun specs that did not pass in the latest results file under --out (default runs/eval).",
    ),
    all_specs: bool = typer.Option(False, "--all", help="Run every spec. With --live, the default is 7 jobs."),
    jobs: int | None = typer.Option(
        None,
        "--jobs",
        help="How many specs to run at once. Default 7 with --all --live, otherwise 1.",
    ),
    waves: bool = typer.Option(
        False,
        "--waves",
        help="One shared warehouse, with specs that do not need each other run at the same time "
        "(at most --jobs at once, default 7).",
    ),
    grade: bool = typer.Option(False, "--grade", help="Grade each spec's Dev output in this same command."),
    profile: str | None = typer.Option(
        None,
        "--profile",
        help="Optional role profile. 'ollama' loads flowsmith.ollama.toml.",
    ),
    model: str | None = typer.Option(None, "--model", help="Model id for every role."),
    ollama_host: str | None = typer.Option(None, "--ollama-host", help="Ollama host. Default http://localhost:11434."),
    max_output_tokens: int = typer.Option(
        LIVE_MAX_OUTPUT_TOKENS,
        help="Max completion tokens for a live Dev call. The other roles use smaller caps.",
    ),
    max_tokens: int | None = typer.Option(
        None,
        "--budget-tokens",
        "--max-tokens",
        help="Live build token budget per spec. Default 100000, or [budget] in flowsmith.toml.",
    ),
    max_dev_attempts: int = typer.Option(
        3,
        "--max-dev-attempts",
        min=1,
        help="Dev attempts per spec. A failure that repeats twice in a row stops the spec sooner.",
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="After pytest passes, ask Tess's model for review notes. Without it Tess makes no model call.",
    ),
    show_tests: bool = typer.Option(
        False,
        "--show-tests",
        help="Put the spec's reference tests in Dev's prompt. Off by default: the tests stay hidden from Dev.",
    ),
    force: bool = typer.Option(False, "--force", help="With --live, rerun specs that have a cached pass."),
    max_cost_usd: float | None = typer.Option(None, "--max-cost-usd", help="Live USD cap per spec. Default 3."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Estimate the Dev call and do not call a model."),
    role_live: bool = typer.Option(
        False,
        "--live",
        help="Use per-role providers from flowsmith.toml. Every role defaults to Claude.",
    ),
    role_provider: list[str] | None = typer.Option(
        None,
        "--role-provider",
        help="Override one role's provider, as riya=ollama. Repeat for more than one role.",
    ),
    role_model: list[str] | None = typer.Option(
        None,
        "--role-model",
        help="Override one role's model, as dev=claude-sonnet-5-5.",
    ),
    dev_model: str | None = typer.Option(
        None,
        "--dev-model",
        help="Dev's model id. Overrides flowsmith.toml. Example: claude-sonnet-5-5.",
    ),
    plan_review_provider: str | None = typer.Option(
        None,
        "--plan-review-provider",
        help="One provider for the four LLM plan reviewers, as ollama. Their other work is unchanged.",
    ),
    plan_review_model: str | None = typer.Option(
        None,
        "--plan-review-model",
        help="Model for the plan reviewers. Default: the provider's default model.",
    ),
) -> None:
    """Run specs in order. mock replays reference files. --live uses flowsmith.toml per role."""
    root = find_repo_root()
    directory = specs_dir if specs_dir.is_absolute() else root / specs_dir
    spec_paths = sorted(directory.glob("*.md"))
    if spec is not None:
        spec_paths = [path for path in spec_paths if load_spec(path).id == spec]
    results_dir = out if out.is_absolute() else root / out
    try:
        spec_paths = filter_spec_paths(spec_paths, only=only, failed=failed, results_dir=results_dir)
    except (ValueError, FileNotFoundError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    if not spec_paths:
        typer.echo(f"No specs matched in {directory}", err=True)
        raise typer.Exit(1)
    if dry_run:
        for path in spec_paths:
            loaded = load_spec(path)
            row = estimate_live_call(
                loaded,
                load_skills(root / "skills", loaded.skills),
                SCENARIOS[loaded.id],
                max_output_tokens,
            )
            typer.echo(
                f"{row['id']}: input~{row['input_tokens_estimate']} "
                f"max_output={row['max_output_tokens']} upper~{row['upper_bound_tokens']}"
            )
        typer.echo("Dry run: no model was called.")
        raise typer.Exit()
    whole_team = provider.lower() in ("anthropic", "claude-code")
    use_roles = (
        role_live
        or provider == "live"
        or whole_team
        or bool(role_provider)
        or bool(role_model)
        or bool(profile)
        or bool(dev_model)
        or bool(plan_review_provider)
        or bool(plan_review_model)
    )
    live = use_roles or provider != "mock"
    role_providers = None
    mix_results: Path | None = None
    several = all_specs or bool(only) or failed
    resolved_jobs = jobs if jobs is not None else (7 if (several and live) or waves else 1)
    if max_tokens is None:
        max_tokens = build_token_budget(root / "flowsmith.toml")
    try:
        if use_roles and (provider in {"mock", "live"} or whole_team):
            config_path = root / "flowsmith.toml"
            if profile:
                config_path = root / f"flowsmith.{profile}.toml"
                if not config_path.is_file():
                    typer.echo(f"Unknown profile {profile!r}. Expected {config_path.name}.", err=True)
                    raise typer.Exit(2)
            config = load_role_config(config_path)
            if ollama_host:
                config = config.model_copy(update={"ollama_host": ollama_host})
            if whole_team or model:
                config = set_all_roles(config, provider.lower() if whole_team else None, model)
            config = apply_dev_model(apply_role_overrides(config, role_provider, role_model), dev_model)
            config = apply_plan_review(config, plan_review_provider, plan_review_model)
            role_providers = build_role_providers(
                config,
                root,
                max_output_tokens=max_output_tokens,
            )
            chosen = role_providers["dev"]
            playbook = dev_playbook_enabled(config.roles["dev"].provider, config.roles["dev"].skill)
            mix_results = _results_dir() / results_filename(config)
        else:
            chosen = build_provider(
                provider,
                root,
                model=model,
                ollama_host=ollama_host,
                max_output_tokens=max_output_tokens,
            )
            playbook = dev_playbook_enabled(str(getattr(chosen, "name", provider)))
        cache: PassCache | None = None
        cache_keys: dict[str, str] = {}
        cached: dict[str, SpecReport] = {}
        if live:
            cache = PassCache(cache_path(root))
            labels = role_model_labels(role_providers or {role: chosen for role in ROLES})
            harness = harness_hash(root)
            for path in spec_paths:
                loaded = load_spec(path)
                cache_keys[loaded.id] = cache_key(loaded, root, labels, harness)
                entry = cache.get(cache_keys[loaded.id])
                if entry is not None and not force:
                    cached[loaded.id] = cached_report(entry)
                    typer.echo(f"{loaded.id}: cached_pass (same spec, tests, harness, and models). --force reruns it.")
        to_run = [path for path in spec_paths if load_spec(path).id not in cached]
        fresh, pr_path = asyncio.run(
            run_sequence(
                to_run,
                target=root / "examples" / "northwind",
                out_dir=out if out.is_absolute() else root / out,
                policy=load_policy(root / "guardrails.yaml"),
                policy_path=root / "guardrails.yaml",
                provider=chosen,
                skills_dir=root / "skills",
                lessons_seed=root / "skills" / "lessons.md",
                project_root=root,
                approve=False,
                open_pr=False,
                live=live,
                max_output_tokens=max_output_tokens,
                max_tokens=max_tokens,
                max_cost_usd=max_cost_usd,
                role_providers=role_providers,
                dev_playbook=playbook,
                jobs=resolved_jobs,
                grade=grade,
                max_dev_attempts=max_dev_attempts,
                review=review,
                show_tests=show_tests,
                waves=waves,
            )
        )
        by_id = {report.id: report for report in fresh}
        reports = [
            cached.get(spec_id) or by_id[spec_id]
            for spec_id in (load_spec(p).id for p in spec_paths)
            if spec_id in cached or spec_id in by_id
        ]
        if cache is not None:
            for report in fresh:
                if report.passed and report.id in cache_keys:
                    cache.put(cache_keys[report.id], report)
            cache.save()
    except typer.Exit:
        raise
    except Exception as exc:
        cause = unwrap_error(exc)
        typer.echo(f"Live eval failed: {type(cause).__name__}: {cause}", err=True)
        raise typer.Exit(1) from cause
    summary = stable_summary(reports)
    typer.echo(
        f"pass {summary['pass_rate']}  iterations {summary['total_iterations']}  "
        f"steps {summary['total_steps']}  cost_usd {summary['total_cost_usd']}"
    )
    for row in summary["specs"]:  # type: ignore[union-attr]
        typer.echo(
            f"  {row['id']}: {'pass' if row['passed'] else 'fail'} "
            f"iterations={row['iterations']} steps={row['steps']} cost={row['cost_usd']}"
        )
    if live:
        for report in reports:
            uncached = max(0, report.input_tokens - report.cached_input_tokens)
            typer.echo(
                f"  {report.id} tokens in={report.input_tokens} out={report.output_tokens} "
                f"cached={report.cached_input_tokens} uncached={uncached} "
                f"cost={report.cost_usd:.4f} wall={report.wall_time_s}s"
            )
    if resolved_jobs > 1 or grade:
        typer.echo(format_run_table(reports))
    typer.echo(f"PR markdown: {pr_path}")
    if live:
        model_name = getattr(chosen, "model", provider)
        result_provider = str(getattr(chosen, "name", provider))
        payload = live_summary(reports, result_provider, str(model_name))
        if snapshot is None:
            if mix_results is not None:
                snapshot = mix_results
            else:
                safe_model = "".join(char if char.isalnum() or char in "._-" else "-" for char in str(model_name))
                snapshot = _results_dir() / f"eval-results-{result_provider}-{safe_model}.json"
        destination = snapshot if snapshot.is_absolute() else root / snapshot
        _overwrite_text(destination, json.dumps(payload, indent=2) + "\n")
        typer.echo(f"Live results: {destination}")
    if snapshot is not None and not live:
        destination = snapshot if snapshot.is_absolute() else root / snapshot
        destination.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"Wrote {destination}")
    if check is not None and not live:
        expected_path = check if check.is_absolute() else root / check
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        if expected != summary:
            typer.echo("Eval metrics differ from the snapshot.", err=True)
            typer.echo(json.dumps({"expected": expected, "actual": summary}, indent=2), err=True)
            raise typer.Exit(1)
    if not all(item.passed for item in reports):
        raise typer.Exit(1)


@app.command()
def compare(
    first: Path = typer.Argument(
        ..., help="Live results JSON, such as docs/eval-results-claude-code-claude-opus-5-5.json."
    ),
    second: Path = typer.Argument(..., help="A second live results JSON to compare against."),
) -> None:
    """Print pass rate and cost per spec for two live results files, side by side."""
    loaded = []
    for path in (first, second):
        try:
            loaded.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            typer.echo(f"Cannot read {path}: {exc}", err=True)
            raise typer.Exit(2) from exc
    try:
        typer.echo(compare_results(loaded[0], loaded[1], (str(first), str(second))))
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc


@trace_app.command("show")
def trace_show(
    run: Path = typer.Argument(..., help="A run directory or a trace.jsonl file."),
) -> None:
    """Pretty-print a FlowSmith trace."""
    target = run if run.is_absolute() or run.exists() else find_repo_root() / run
    typer.echo(format_trace(load_trace(target)))


@app.command("spec-check")
def spec_check(path: Path) -> None:
    """Parse a spec and print its id. Useful for debugging front matter."""
    spec = load_spec(path if path.is_absolute() else find_repo_root() / path)
    typer.echo(f"{spec.id}: {spec.title}")


lessons_app = typer.Typer(
    help="Read the notes kept from failed iterations.", no_args_is_help=True, add_completion=False
)
app.add_typer(lessons_app, name="lessons")


@lessons_app.command("propose")
def lessons_propose(
    paths: list[Path] | None = typer.Argument(None, help="lessons.md files or run folders. Default: runs/."),
    min_notes: int = typer.Option(3, "--min-notes", min=1, help="Notes a group needs to count as stable."),
    min_runs: int = typer.Option(2, "--min-runs", min=1, help="Runs a group needs to count as stable."),
    out: Path | None = typer.Option(None, "--out", help="Write the draft here instead of printing it."),
) -> None:
    """Group repeated notes and draft skill-pack changes. Writes only the draft; a person reviews it."""
    from flowsmith.lesson_clusters import cluster, proposal, read_runs

    targets = paths or [find_repo_root() / "runs"]
    missing = [str(path) for path in targets if not path.exists()]
    if missing:
        typer.echo(f"not found: {', '.join(missing)}", err=True)
        raise typer.Exit(2)
    if out is not None and out.resolve().is_relative_to((find_repo_root() / "skills").resolve()):
        typer.echo("--out may not write into skills/: a person changes skill packs by hand.", err=True)
        raise typer.Exit(2)
    text = proposal(cluster(read_runs(targets)), min_notes=min_notes, min_runs=min_runs)
    if out is None:
        typer.echo(text, nl=False)
    else:
        _overwrite_text(out, text)
        typer.echo(f"wrote {out}")


skills_app = typer.Typer(help="Run a versioned data-engineering skill.", no_args_is_help=True, add_completion=False)
app.add_typer(skills_app, name="skills")


@skills_app.command("list")
def skills_list() -> None:
    """List skills with name, version, and description."""
    from flowsmith.skills import get_registry

    for skill in get_registry().list():
        typer.echo(f"{skill.name}@{skill.version}  {skill.description}")


@skills_app.command("run")
def skills_run(
    name: str = typer.Argument(..., help="Skill name, or name@version."),
    input_item: list[str] | None = typer.Option(None, "--input", help="One field, as key=value. Repeat for more."),
    workspace: Path = typer.Option(Path("."), help="Workspace for DuckDB files and CSVs."),
) -> None:
    """Run one skill. Prints the output and the run record."""
    from flowsmith.skills import SkillContext, execute
    from flowsmith.tracing import Tracer

    values: dict[str, str] = {}
    for item in input_item or []:
        if "=" not in item:
            typer.echo(f"--input must look like key=value, not {item!r}", err=True)
            raise typer.Exit(1)
        key, value = item.split("=", 1)
        values[key] = value
    root = workspace if workspace.is_absolute() else Path.cwd() / workspace
    root.mkdir(parents=True, exist_ok=True)
    trace_path = root / "runs" / "skills" / f"{name.split('@', 1)[0]}.jsonl"
    output, record = execute(name, values, SkillContext(root), Tracer(trace_path, name))
    typer.echo(output.model_dump_json())
    typer.echo(record.model_dump_json())


@app.command()
def grade(
    spec: str = typer.Option(..., "--spec", help="Spec id, such as staging_ingest."),
    artifacts: Path = typer.Option(..., "--artifacts", help="Directory of Dev output to grade."),
) -> None:
    """Run the hidden reference tests against a Dev artifact directory."""
    root = find_repo_root()
    directory = artifacts if artifacts.is_absolute() else root / artifacts
    passed, failed, output = grade_artifacts(spec, directory, root)
    if output.strip() == "no Dev output to grade":
        typer.echo("no Dev output to grade")
        raise typer.Exit(1)
    typer.echo(f"{spec}: {passed} passed, {failed} failed")
    for line in failure_lines(output):
        typer.echo(line)
    typer.echo(f"Wrote {directory / 'grade.txt'}")
    if failed:
        raise typer.Exit(1)


@app.command()
def autopilot(
    spec: str | None = typer.Option(None, "--spec", help="One spec id. The default queue is all seven specs."),
    resume: bool = typer.Option(False, "--resume", help="Continue from the last checkpointed stage."),
    provider: str = typer.Option("mock", help="Provider when not using per-role config. CI and the default use mock."),
    out: Path = typer.Option(Path("runs/autopilot"), help="Checkpoint, status, and alert directory."),
    role_live: bool = typer.Option(
        False,
        "--live",
        help="Use per-role providers from flowsmith.toml. Does not push or open a pull request.",
    ),
    role_provider: list[str] | None = typer.Option(
        None,
        "--role-provider",
        help="Override one role, as dev=ollama. Repeat for more than one role.",
    ),
    role_model: list[str] | None = typer.Option(
        None,
        "--role-model",
        help="Override one role's model, as dev=qwen2.5-coder:14b.",
    ),
) -> None:
    """Chain Riya through Leo for one spec or the queue. Does not push, open a PR, or merge."""
    root = find_repo_root()
    spec_paths = sorted((root / "specs").glob("*.md"))
    if spec is not None:
        spec_paths = [path for path in spec_paths if load_spec(path).id == spec]
    if not spec_paths:
        typer.echo("No specs matched.", err=True)
        raise typer.Exit(1)
    docs = {load_spec(path).id: load_spec(path) for path in spec_paths}
    use_roles = role_live or provider == "live" or bool(role_provider) or bool(role_model)
    playbook = False
    if use_roles or provider != "mock":
        config = load_role_config(root / "flowsmith.toml")
        config = apply_role_overrides(config, role_provider, role_model)
        if provider not in {"mock", "live"} and not role_live and not role_provider:
            roles = {name: choice.model_copy(update={"provider": provider}) for name, choice in config.roles.items()}
            config = config.model_copy(update={"roles": roles})
        providers = build_role_providers(config, root)
        playbook = dev_playbook_enabled(config.roles["dev"].provider, config.roles["dev"].skill)
    else:
        mock = MockProvider(root)
        providers = {name: mock for name in ROLES}
    out_dir = out if out.is_absolute() else root / out
    workspace = out_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    runner = ProviderStageRunner(
        providers,
        docs,
        load_policy(root / "guardrails.yaml"),
        root / "skills",
        playbook=playbook,
        workspace=workspace,
    )
    code, summary = run_autopilot(
        list(docs),
        runner,
        load_autopilot_policy(root / "flowsmith.toml"),
        out_dir,
        resume=resume,
    )
    typer.echo(summary)
    if code:
        typer.echo(f"Autopilot paused. See {out_dir / 'ALERT.md'}", err=True)
        raise typer.Exit(code)
