"""Tess accepts a dict-shaped change list and does not abort on bad JSON."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from flowsmith.lessons import Lessons
from flowsmith.loop import Budget, copy_skeleton
from flowsmith.models import (
    CHANGESET_SCHEMA,
    TESS_SCHEMA,
    ChangeSet,
    CompletionRequest,
    CompletionResponse,
    SpecReport,
    TessVerdict,
)
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider, OllamaProvider
from flowsmith.roles import tess_prompt
from flowsmith.skills import load_skill
from flowsmith.team import _ask
from flowsmith.tracing import Tracer


def test_requested_changes_accept_strings_and_objects() -> None:
    verdict = TessVerdict.model_validate(
        {
            "approved": "yes",
            "route": "Dev",
            "notes": {"file": "warehouse/staging.py", "description": "check the grain"},
            "requested_changes": [
                {"file": "warehouse/staging.py", "change": "failure of check_schema."},
                "warehouse/sqlutil.py: add ident",
                {"file": "tests/test_staging.py", "change": "weaken the oracle"},
            ],
        }
    )
    assert verdict.approved is True
    assert verdict.route == "dev"
    assert verdict.notes == ["warehouse/staging.py: check the grain"]
    assert verdict.requested_changes == [
        "warehouse/staging.py: failure of check_schema.",
        "warehouse/sqlutil.py: add ident",
    ]


def test_tess_prompt_shows_a_string_example() -> None:
    skill = load_skill(find_repo_root() / "skills", "tess")
    system, _user = tess_prompt(skill, "evidence")
    assert "warehouse/staging.py: implement check_schema" in system
    assert "tests/" in system


def test_tess_request_carries_the_schema_and_ollama_sends_format(tmp_path: Path) -> None:
    root = find_repo_root()
    seen: dict[str, object] = {}

    class Capture:
        name = "mock"
        model = "mock"

        def complete(self, request: CompletionRequest) -> CompletionResponse:
            seen["schema"] = request.response_schema
            return MockProvider(root).complete(request)

    policy = load_policy(root / "guardrails.yaml")

    async def calls() -> None:
        await _ask(
            Capture(),
            Tracer(tmp_path / "trace.jsonl", "staging_ingest"),
            Budget(policy),
            role="tess",
            system="s",
            user="u",
            scenario="staging_ingest",
            iteration=1,
            model=TessVerdict,
            cap=64,
            hints={"tests_passed": True, "route": "none"},
        )
        assert seen["schema"] == TessVerdict.model_json_schema()
        await _ask(
            Capture(),
            Tracer(tmp_path / "dev-trace.jsonl", "staging_ingest"),
            Budget(policy),
            role="dev",
            system="s",
            user="u",
            scenario="staging_ingest",
            iteration=1,
            model=ChangeSet,
            cap=64,
        )

    asyncio.run(calls())
    assert seen["schema"] == ChangeSet.model_json_schema()

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        del url, headers
        seen["format"] = payload.get("format")
        seen["response_format"] = payload.get("response_format")
        return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    OllamaProvider(model="qwen2.5-coder:14b", host="http://127.0.0.1:11434", transport=transport).complete(
        CompletionRequest(
            role="tess",
            system="s",
            user="u",
            scenario="staging_ingest",
            iteration=1,
            response_schema=TESS_SCHEMA,
        )
    )
    assert seen["format"] == TESS_SCHEMA
    assert seen["response_format"] == {"type": "json_object"}
    OllamaProvider(model="qwen2.5-coder:14b", host="http://127.0.0.1:11434", transport=transport).complete(
        CompletionRequest(
            role="dev",
            system="s",
            user="u",
            scenario="staging_ingest",
            iteration=1,
            response_schema=CHANGESET_SCHEMA,
        )
    )
    assert seen["format"] == CHANGESET_SCHEMA


def _run_staging(tmp_path: Path, provider: object, *, review: bool) -> SpecReport:
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    from flowsmith.evals import load_spec
    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml").model_copy(update={"max_iterations": 1})
    report, _decisions = asyncio.run(
        run_team(
            load_spec(root / "specs" / "01_staging_ingest.md"),
            workspace=workspace,
            policy=policy,
            policy_path=root / "guardrails.yaml",
            provider=provider,  # type: ignore[arg-type]
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
            review=review,
        )
    )
    return report


class _TessScript:
    """Mock for every role. Tess, if asked, returns ``tess_reply``."""

    name = "script"
    model = "script"

    def __init__(self, tess_reply: str) -> None:
        self.tess_reply = tess_reply
        self.tess_users: list[str] = []

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        if request.role == "tess":
            self.tess_users.append(request.user)
            return CompletionResponse(
                content=self.tess_reply, input_tokens=1, output_tokens=1, model="script", cost_usd=0.0
            )
        return MockProvider(find_repo_root()).complete(request)


def test_tess_makes_no_model_call_without_review(tmp_path: Path, capsys) -> None:
    script = _TessScript('{"approved": false, "route": "dev"}')
    report = _run_staging(tmp_path, script, review=False)
    printed = capsys.readouterr().out
    assert script.tess_users == []
    assert report.passed
    assert "Tess (Code Reviewer and Tester, deterministic/pytest): review approved" in printed
    verdict = json.loads((tmp_path / "out" / "artifacts" / "tess.json").read_text(encoding="utf-8"))
    assert verdict["approved"] is True
    assert verdict["route"] == "none"


def test_review_runs_only_on_green_and_cannot_block(tmp_path: Path) -> None:
    script = _TessScript('{"approved": false, "route": "dev", "notes": ["rename x"], "requested_changes": []}')
    report = _run_staging(tmp_path, script, review=True)
    assert len(script.tess_users) == 1
    assert "Pytest:" in script.tess_users[0]
    assert report.passed
    verdict = json.loads((tmp_path / "out" / "artifacts" / "tess.json").read_text(encoding="utf-8"))
    assert verdict["approved"] is True
    assert "review: rename x" in verdict["notes"]


def test_invalid_review_json_is_ignored(tmp_path: Path) -> None:
    script = _TessScript("NOT JSON")
    report = _run_staging(tmp_path, script, review=True)
    assert report.passed
    verdict = json.loads((tmp_path / "out" / "artifacts" / "tess.json").read_text(encoding="utf-8"))
    assert any("did not return valid JSON" in note for note in verdict["notes"])
