"""The reference tests are a hidden oracle: Dev's prompt never contains them unless asked."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from flowsmith.evals import load_spec
from flowsmith.lessons import Lessons
from flowsmith.loop import copy_skeleton
from flowsmith.models import CompletionRequest, CompletionResponse
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider

# A name that only appears in examples/northwind/tests/test_staging.py.
MARKER = "test_stage_all_counts_known_extracts"


def _dev_prompts(tmp_path: Path, *, show_tests: bool) -> tuple[list[str], bool]:
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    prompts: list[str] = []

    class Recorder:
        name = "recorder"
        model = "recorder"

        def complete(self, request: CompletionRequest) -> CompletionResponse:
            if request.role == "dev":
                prompts.append(request.system + "\n" + request.user)
            return MockProvider(root).complete(request)

    from flowsmith.team import run_team

    report, _decisions = asyncio.run(
        run_team(
            load_spec(root / "specs" / "01_staging_ingest.md"),
            workspace=workspace,
            policy=load_policy(root / "guardrails.yaml"),
            policy_path=root / "guardrails.yaml",
            provider=Recorder(),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
            show_tests=show_tests,
        )
    )
    assert report.passed
    return prompts, report.tests_visible


def test_dev_never_sees_the_reference_tests_by_default(tmp_path: Path) -> None:
    prompts, visible = _dev_prompts(tmp_path, show_tests=False)
    assert prompts
    assert visible is False
    assert all(MARKER not in prompt for prompt in prompts)
    assert all("Tests this spec must pass" not in prompt for prompt in prompts)


def test_show_tests_puts_them_in_the_prompt_and_the_report_says_so(tmp_path: Path) -> None:
    prompts, visible = _dev_prompts(tmp_path, show_tests=True)
    assert visible is True
    assert any(MARKER in prompt for prompt in prompts)


@pytest.mark.parametrize("name", ["fuzz_expected.json"])
def test_fuzz_hashes_do_not_contain_results(name: str) -> None:
    text = (find_repo_root() / "examples" / "northwind" / "tests" / name).read_text(encoding="utf-8")
    assert "earned_amount" not in text and "." not in text.replace(".json", "")
