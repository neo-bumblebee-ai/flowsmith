"""Offline live path: fake HTTP through Riya, Ava, Dev, Tess, Dex, and Leo."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from flowsmith.catalog import SCENARIOS, read_scenario_files
from flowsmith.cli import app
from flowsmith.evals import load_spec
from flowsmith.lessons import Lessons
from flowsmith.live import run_spec_live
from flowsmith.loop import copy_skeleton
from flowsmith.mcp_client import unwrap_error
from flowsmith.models import DeployDoc, DesignDoc, LaunchDoc, RequirementsDoc, SpecReport, TessVerdict
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import ANTHROPIC_MIN_MAX_TOKENS, AnthropicProvider, LLMProvider, OllamaProvider
from flowsmith.role_config import load_role_config, results_filename
from flowsmith.roles import contract_yaml
from flowsmith.skills import load_skills

runner = CliRunner()
SPEC_MARKER = "fictional property, casualty, and trade-credit insurer"
RIYA_MARKER = "RIYA_ONLY_SUMMARY"
DESIGN_MARKER = "AVA_ONLY_DESIGN"


def test_unwrap_task_group_exception() -> None:
    inner = RuntimeError("staging.py is outside the write allowlist")
    group = ExceptionGroup("unhandled errors in a TaskGroup", [inner])
    assert unwrap_error(group) is inner
    nested = ExceptionGroup("unhandled errors in a TaskGroup", [group])
    assert unwrap_error(nested) is inner


def test_provider_isinstance_does_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    del monkeypatch
    provider = _claude(lambda *_args, **_kwargs: {})
    assert isinstance(provider, LLMProvider)


def _requirements() -> str:
    return json.dumps(
        RequirementsDoc(
            summary=RIYA_MARKER,
            business_rules=["Stage every known extract."],
            entities=["policyholder"],
            grain="one row per source row",
            acceptance=["Known CSVs land in staging tables."],
            assumptions=["The extracts are synthetic."],
        ).model_dump()
    )


def _design(include_connect: bool) -> str:
    if include_connect:
        yaml_text = contract_yaml("staging_ingest", load_spec(find_repo_root() / "specs" / "01_staging_ingest.md").body)
    else:
        yaml_text = (
            "modules:\n- path: warehouse/sqlutil.py\n  names: [ident]\ntables:\n- name: fact_extra_0\n  columns: [id]\n"
        )
    return json.dumps(
        DesignDoc(
            summary="design",
            design_md=f"# Design\n{DESIGN_MARKER}\n",
            contract_yaml=yaml_text,
        ).model_dump()
    )


def _dev_files(complete: bool) -> str:
    if complete:
        root = find_repo_root() / "examples" / "northwind"
        files = [
            {"path": path, "content": text} for path, text in read_scenario_files(root, SCENARIOS["staging_ingest"], 2)
        ]
    else:
        files = [
            {
                "path": "warehouse/sqlutil.py",
                "content": "def ident(name: str) -> str:\n    return name\n",
            },
            {"path": "warehouse/staging.py", "content": "SCHEMAS: dict[str, list[str]] = {}\n"},
        ]
    return json.dumps({"summary": "dev", "files": files})


def _reply(content: str) -> dict[str, object]:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "prompt_tokens_details": {"cached_tokens": 3},
        },
    }


CLAUDE_URL = "anthropic://messages"


class _Stream:
    def __init__(self, message: object) -> None:
        self._message = message

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self._message


def _claude(transport, max_output_tokens: int = 128) -> AnthropicProvider:
    """A real AnthropicProvider whose SDK client replays the chat-shaped fake transport."""

    def stream(**params: object) -> _Stream:
        system = params["system"][0]["text"]  # type: ignore[index]
        user = params["messages"][0]["content"]  # type: ignore[index]
        payload = {
            "model": params["model"],
            "max_tokens": params["max_tokens"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        reply = transport(CLAUDE_URL, {}, payload)
        usage = reply.get("usage", {})
        cached = int(usage.get("prompt_tokens_details", {}).get("cached_tokens", 0))
        message = SimpleNamespace(
            model=params["model"],
            stop_reason="end_turn",
            stop_details=None,
            content=[SimpleNamespace(type="text", text=reply["choices"][0]["message"]["content"])],
            usage=SimpleNamespace(
                input_tokens=int(usage.get("prompt_tokens", 0)) - cached,
                output_tokens=int(usage.get("completion_tokens", 0)),
                cache_read_input_tokens=cached,
                cache_creation_input_tokens=0,
            ),
        )
        return _Stream(message)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return AnthropicProvider(client=client, max_output_tokens=max_output_tokens)


def _transport(calls: list[dict[str, object]], *, complete_code: bool, bad_contract: bool):
    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        messages = payload["messages"]
        assert isinstance(messages, list)
        system = str(messages[0]["content"])
        user = str(messages[1]["content"])
        calls.append({"url": url, "headers": headers, "system": system, "user": user, "payload": payload})
        if "Plan review" in system:
            return _reply(json.dumps({"verdict": "go", "items": []}))
        if "You are Riya," in system:
            return _reply(_requirements())
        if "You are Ava," in system:
            return _reply(_design(include_connect=not bad_contract))
        if "You are Dev," in system:
            return _reply(_dev_files(complete_code))
        if "You are Tess," in system:
            return _reply(TessVerdict(approved=True, route="none", notes=["ok"]).model_dump_json())
        if "You are Dex," in system:
            return _reply(
                DeployDoc(
                    branch="flowsmith/northwind",
                    commit_message="stage",
                    version="0.1.0",
                    ddl="-- version: 0.1.0\n",
                    pr_summary="stage",
                ).model_dump_json()
            )
        if "You are Leo," in system:
            return _reply(
                LaunchDoc(
                    decision="go",
                    summary="go",
                    checklist=["tests green"],
                    row_count=5,
                    dq_ok=True,
                    idempotent=True,
                ).model_dump_json()
            )
        raise AssertionError(system[:80])

    return transport


def _roles(calls: list[dict[str, object]]) -> list[str]:
    found: list[str] = []
    for call in calls:
        system = str(call["system"])
        for name in ("Riya", "Ava", "Dev", "Tess", "Dex", "Leo"):
            if f"You are {name}," in system:
                found.append(name)
                break
    return found


def _build_roles(calls: list[dict[str, object]]) -> list[str]:
    """Role order with plan-review calls removed. Those calls are not the build."""
    return [role for call, role in zip(calls, _roles(calls), strict=True) if "Plan review" not in str(call["system"])]


def _assert_isolation(calls: list[dict[str, object]]) -> None:
    by_role: dict[str, list[dict[str, object]]] = {}
    for call, role in zip(calls, _roles(calls), strict=True):
        by_role.setdefault(role, []).append(call)
    riya_user = str(by_role["Riya"][0]["user"])
    assert SPEC_MARKER in riya_user
    for call in by_role["Ava"]:
        user = str(call["user"])
        assert RIYA_MARKER in user
        assert SPEC_MARKER not in user
        assert "Interface section" not in user
        assert DESIGN_MARKER not in user
    for call in by_role["Dev"]:
        if "Plan review" in str(call["system"]):
            continue
        system = str(call["system"])
        user = str(call["user"])
        assert "modules:" in system
        assert user.startswith("Design:\n") or user.startswith("Current files:\n")
        if user.startswith("Design:\n"):
            assert DESIGN_MARKER in user
            assert "Tess feedback:" in user
        else:
            assert "Latest failure:" in user
        assert RIYA_MARKER not in system
        assert RIYA_MARKER not in user
        # Dev reads the spec's own rules, verbatim. A design can drop fixed data on the way.
        assert SPEC_MARKER in system
        assert "## The rest of the spec, verbatim" in system
        assert SPEC_MARKER not in user


async def _run(provider: AnthropicProvider | OllamaProvider, out_dir: Path) -> SpecReport:
    root = find_repo_root()
    workspace = out_dir / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    skills = load_skills(root / "skills", ["riya"])
    lessons = Lessons(out_dir / "lessons.md", "# Lessons\n")
    report, _decisions = await run_spec_live(
        spec,
        workspace=workspace,
        policy=load_policy(root / "guardrails.yaml"),
        policy_path=root / "guardrails.yaml",
        provider=provider,
        skills=skills,
        lessons=lessons,
        out_dir=out_dir / spec.id,
        reference=root / "examples" / "northwind",
        max_output_tokens=128,
    )
    return report


@pytest.mark.parametrize("kind", ["anthropic", "ollama"])
def test_live_six_roles_run_end_to_end(
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stale = tmp_path / kind / "staging_ingest" / "artifacts" / "dev" / "staging.py"
    stale.parent.mkdir(parents=True)
    stale.write_text("STALE\n", encoding="utf-8")
    calls: list[dict[str, object]] = []
    transport = _transport(calls, complete_code=True, bad_contract=False)
    if kind == "anthropic":
        provider: AnthropicProvider | OllamaProvider = _claude(transport)
    else:
        provider = OllamaProvider(model="llama3.2", host="http://127.0.0.1:11434", transport=transport)
    report = asyncio.run(_run(provider, tmp_path / kind))
    printed = capsys.readouterr().out
    roles = _build_roles(calls)
    # Tess's verdict is deterministic, so Tess makes no model call.
    assert roles[:5] == ["Riya", "Ava", "Dev", "Dex", "Leo"]
    assert "Tess" not in roles
    assert "plan approved: 5/5 go after 1 rounds" in printed
    assert "deterministic/pytest): review approved, tests passed" in printed
    _assert_isolation(calls)
    assert report.passed
    assert report.stopped_role == ""
    assert "pipeline: complete end-to-end" in printed
    assert not stale.exists()
    artifacts = tmp_path / kind / "staging_ingest" / "artifacts"
    assert (artifacts / "requirements.md").read_text(encoding="utf-8").startswith("# Requirements")
    assert RIYA_MARKER in (artifacts / "requirements.md").read_text(encoding="utf-8")
    assert (artifacts / "design.md").is_file()
    assert "connect" in (artifacts / "contract.yaml").read_text(encoding="utf-8")
    assert (artifacts / "dev" / "warehouse" / "sqlutil.py").is_file()
    assert (artifacts / "tess.json").is_file()
    assert (artifacts / "dex.json").is_file()
    assert "Decision:" in (artifacts / "launch_report.md").read_text(encoding="utf-8")
    assert (artifacts / "pipeline.txt").read_text(encoding="utf-8").strip() == "pipeline: complete end-to-end"
    dev_call = next(
        call
        for call, role in zip(calls, _roles(calls), strict=True)
        if role == "Dev" and "Plan review" not in str(call["system"])
    )
    payload = dev_call["payload"]
    assert isinstance(payload, dict)
    if kind == "ollama":
        assert payload["options"]["num_predict"] == 128  # type: ignore[index]
        assert payload["format"]["properties"]["files"]["type"] == "array"  # type: ignore[index]
    else:
        assert payload["max_tokens"] == ANTHROPIC_MIN_MAX_TOKENS
    if kind == "anthropic":
        assert calls[0]["url"] == CLAUDE_URL
        assert report.cost_usd > 0
    else:
        assert calls[0]["url"] == "http://127.0.0.1:11434/api/chat"
        assert "Authorization" not in calls[0]["headers"]  # type: ignore[operator]
        assert report.cost_usd == 0


def test_denied_root_path_is_fed_back_and_the_retry_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls: list[dict[str, object]] = []

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        messages = payload["messages"]
        assert isinstance(messages, list)
        system = str(messages[0]["content"])
        user = str(messages[1]["content"])
        calls.append({"url": url, "headers": headers, "system": system, "user": user, "payload": payload})
        if "Plan review" in system:
            return _reply(json.dumps({"verdict": "go", "items": []}))
        if "You are Riya," in system:
            return _reply(_requirements())
        if "You are Ava," in system:
            return _reply(_design(include_connect=True))
        if "You are Dev," in system:
            payload = json.loads(_dev_files(True))
            for item in payload["files"]:
                if item["path"] == "warehouse/staging.py":
                    item["path"] = "staging.py"
            payload["files"].append({"path": "README.md", "content": "no\n"})
            return _reply(json.dumps(payload))
        if "You are Tess," in system:
            return _reply(TessVerdict(approved=True, route="none", notes=["ok"]).model_dump_json())
        if "You are Dex," in system:
            return _reply(
                DeployDoc(
                    branch="flowsmith/northwind",
                    commit_message="stage",
                    version="0.1.0",
                    ddl="-- version: 0.1.0\n",
                    pr_summary="stage",
                ).model_dump_json()
            )
        if "You are Leo," in system:
            return _reply(
                LaunchDoc(
                    decision="go",
                    summary="go",
                    checklist=["tests green"],
                    row_count=5,
                    dq_ok=True,
                    idempotent=True,
                ).model_dump_json()
            )
        raise AssertionError(system[:80])

    provider = _claude(transport)
    report = asyncio.run(_run(provider, tmp_path))
    printed = capsys.readouterr().out
    roles = _build_roles(calls)
    dev_calls = [
        call
        for call, role in zip(calls, _roles(calls), strict=True)
        if role == "Dev" and "Plan review" not in str(call["system"])
    ]
    assert "warehouse/**/*.py" in str(dev_calls[0]["system"])
    assert len(dev_calls) == 1
    assert "write denied: staging.py -> warehouse/staging.py" in printed
    assert "write denied: README.md" in printed
    assert "Dex" in roles
    assert report.passed
    assert report.iterations == 1
    assert "pipeline: complete end-to-end" in printed
    assert "ExceptionGroup" not in printed


def test_cli_prints_the_task_group_cause(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    destination = _results_path()
    destination.write_text("STALE\n", encoding="utf-8")

    async def boom(*_args: object, **_kwargs: object) -> None:
        raise ExceptionGroup(
            "unhandled errors in a TaskGroup",
            [RuntimeError("staging.py is outside the write allowlist")],
        )

    monkeypatch.setattr("flowsmith.cli.run_sequence", boom)
    try:
        result = runner.invoke(
            app,
            ["eval", "--provider", "claude-code", "--spec", "staging_ingest", "--out", str(tmp_path / "out")],
        )
        combined = result.stdout + (result.stderr or "")
        assert result.exit_code == 1
        assert "staging.py is outside the write allowlist" in combined
        assert "Live eval failed: RuntimeError:" in combined
        assert destination.read_text(encoding="utf-8") == "STALE\n"
    finally:
        destination.unlink(missing_ok=True)


def test_tess_blocks_dex_until_the_contract_matches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls: list[dict[str, object]] = []
    provider = _claude(_transport(calls, complete_code=False, bad_contract=False), 64)
    report = asyncio.run(_run(provider, tmp_path))
    printed = capsys.readouterr().out
    roles = _build_roles(calls)
    assert "Dex" not in roles
    assert "Leo" not in roles
    # The same interface failure twice in a row stops Dev early.
    assert roles.count("Dev") == 2
    assert roles.count("Tess") == 0
    assert roles.count("Ava") == 1
    _assert_isolation(calls)
    assert not report.passed
    assert report.stopped_role == "Dev"
    assert report.stop_reason == "repeated_failure"
    assert report.dev_attempts == 2
    assert "deterministic/interface-check" in printed
    assert "missing fn" in printed
    assert "pipeline: stopped at Dev (same failure twice in a row)" in printed
    artifacts = tmp_path / "staging_ingest" / "artifacts"
    assert (artifacts / "tess-interface.txt").is_file()
    assert "You must define exactly these names" in (artifacts / "tess-interface.txt").read_text(encoding="utf-8")
    assert not (artifacts / "dex.json").exists()
    assert not (artifacts / "launch_report.md").exists()


def test_invented_table_is_dropped_before_dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls: list[dict[str, object]] = []
    provider = _claude(_transport(calls, complete_code=False, bad_contract=True), 64)
    report = asyncio.run(_run(provider, tmp_path))
    roles = _build_roles(calls)
    ava_users = [str(call["user"]) for call, role in zip(calls, _roles(calls), strict=True) if role == "Ava"]
    assert roles.count("Ava") == 1
    assert "Dev" in roles
    assert "warehouse/sqlutil.py" in ava_users[0]
    assert "connect" in ava_users[0]
    assert "def test_" not in ava_users[0]
    contract = (tmp_path / "workspace" / "contract.yaml").read_text(encoding="utf-8")
    assert "fact_extra_0" not in contract
    assert "Dex" not in roles
    assert "Leo" not in roles
    assert report.stopped_role == "Dev"
    assert report.stop_reason == "repeated_failure"
    assert SPEC_MARKER not in ava_users[0]


def _report() -> SpecReport:
    return SpecReport(
        id="staging_ingest",
        title="Stage extracts",
        passed=True,
        iterations=1,
        steps=4,
        cost_usd=0.01,
        tokens=20,
        stop_reason="approved",
        tests_passed=True,
        review_approved=True,
        trace_path="trace.jsonl",
        pr_status="pending",
        mode="live",
    )


def _results_path() -> Path:
    """``--provider claude-code`` uses flowsmith.toml, so the file is named after every role's model."""
    root = find_repo_root()
    return Path(os.environ["FLOWSMITH_RESULTS_DIR"]) / results_filename(load_role_config(root / "flowsmith.toml"))


def test_crash_exits_nonzero_and_leaves_the_results_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    destination = _results_path()
    destination.write_text("STALE\n", encoding="utf-8")

    def boom(*_args: object, **_kwargs: object) -> None:
        raise TypeError("boom before any role")

    monkeypatch.setattr("flowsmith.cli.run_sequence", boom)
    try:
        result = runner.invoke(
            app,
            ["eval", "--provider", "claude-code", "--spec", "staging_ingest", "--out", str(tmp_path / "out")],
        )
        assert result.exit_code == 1
        combined = result.stdout + (result.stderr or "")
        assert "Live eval failed: TypeError: boom before any role" in combined
        assert destination.read_text(encoding="utf-8") == "STALE\n"
    finally:
        destination.unlink(missing_ok=True)


def test_completed_live_run_overwrites_the_results_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    destination = _results_path()
    destination.write_text("STALE\n", encoding="utf-8")
    seen: dict[str, str] = {}

    async def finished(*_args: object, **_kwargs: object) -> tuple[list[SpecReport], Path]:
        seen["during"] = destination.read_text(encoding="utf-8")
        pr = tmp_path / "pr.md"
        pr.write_text("pending\n", encoding="utf-8")
        return [_report()], pr

    monkeypatch.setattr("flowsmith.cli.run_sequence", finished)
    try:
        result = runner.invoke(
            app,
            ["eval", "--provider", "claude-code", "--spec", "staging_ingest", "--out", str(tmp_path / "out")],
        )
        assert result.exit_code == 0, result.stdout + (result.stderr or "")
        assert seen["during"] == "STALE\n"
        payload = json.loads(destination.read_text(encoding="utf-8"))
        assert payload["provider"] == "claude-code"
        assert payload["model"] == load_role_config(find_repo_root() / "flowsmith.toml").roles["dev"].model
        assert payload["specs"][0]["passed"] is True
        assert "STALE" not in destination.read_text(encoding="utf-8")
    finally:
        destination.unlink(missing_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        temporary.unlink(missing_ok=True)


def test_leo_cannot_block_a_launch_the_checks_support(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict[str, object]] = []
    inner = _transport(calls, complete_code=True, bad_contract=False)

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        messages = payload["messages"]
        assert isinstance(messages, list)
        if "You are Leo," in str(messages[0]["content"]) and "Plan review" not in str(messages[0]["content"]):
            inner(url, headers, payload)
            return _reply(
                LaunchDoc(
                    decision="no-go",
                    summary="dq_rules and idempotent_restart were not run",
                    checklist=["skills not run"],
                    row_count=5,
                    dq_ok=False,
                    idempotent=False,
                ).model_dump_json()
            )
        return inner(url, headers, payload)

    report = asyncio.run(_run(_claude(transport), tmp_path))
    printed = capsys.readouterr().out
    assert report.passed
    assert report.stop_reason == "approved"
    launch = (tmp_path / "staging_ingest" / "artifacts" / "launch_report.md").read_text(encoding="utf-8")
    assert "Decision: **go**" in launch
    assert "Leo advisory (not blocking): dq_rules and idempotent_restart were not run" in launch
    assert "pipeline: complete end-to-end" in printed


def _reviewers_say(item: str, calls: list[dict[str, object]]):
    inner = _transport(calls, complete_code=True, bad_contract=False)

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        messages = payload["messages"]
        assert isinstance(messages, list)
        if "Plan review" in str(messages[0]["content"]):
            inner(url, headers, payload)
            return _reply(json.dumps({"verdict": "changes", "items": [item]}))
        return inner(url, headers, payload)

    return transport


def _plan_reviews(calls: list[dict[str, object]]) -> int:
    return sum(1 for call in calls if "Plan review" in str(call["system"]))


def test_a_style_note_does_not_send_the_plan_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict[str, object]] = []
    note = "The deploy block has no commit summary. Add a one-line summary so Dex can record it."
    report = asyncio.run(_run(_claude(_reviewers_say(note, calls)), tmp_path))
    printed = capsys.readouterr().out
    assert report.passed
    assert "plan approved: 5/5 go after 1 rounds" in printed
    assert _plan_reviews(calls) == 4


def test_reviewers_block_only_in_the_first_round(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict[str, object]] = []
    item = "The plan has no entry for `connect`, which the locked interface requires. Add it."
    report = asyncio.run(_run(_claude(_reviewers_say(item, calls)), tmp_path))
    printed = capsys.readouterr().out
    assert report.passed
    assert "plan approved: 5/5 go after 2 rounds" in printed
    assert "not re-asked: the review round limit is reached" in printed
    # Four reviewers in round 1. Round 2 is gated by Tess's deterministic check only.
    assert _plan_reviews(calls) == 4
