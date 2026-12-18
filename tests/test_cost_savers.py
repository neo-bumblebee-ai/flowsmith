"""Deterministic Tess, the Dev attempt cap, edit retries, the pass cache, and compare."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from flowsmith.cli import app
from flowsmith.edits import EDIT_INSTRUCTIONS, apply_edits
from flowsmith.evals import compare_results, load_spec
from flowsmith.lessons import Lessons
from flowsmith.loop import copy_skeleton
from flowsmith.models import ChangeSet, CompletionRequest, CompletionResponse, FileEdit, SpecReport
from flowsmith.pass_cache import PassCache, cache_key, cached_report
from flowsmith.plan_gate import pytest_feedback, stop_signature
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider

runner = CliRunner()

PYTEST_OUTPUT = """FF.                                                                      [100%]
=================================== FAILURES ===================================
___________________________________ test_eq ____________________________________

    def test_eq():
        a = [1, 2]
>       assert a == [1, 3]
E       assert [1, 2] == [1, 3]
E         At index 1 diff: 2 != 3

tests/test_x.py:6: AssertionError
___________________________________ test_key ___________________________________

    def test_key():
>       helper({})

tests/test_x.py:9:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

    def helper(x):
>       return x["missing"]
E       KeyError: 'missing'

warehouse/x.py:2: KeyError
=========================== short test summary info ============================
FAILED tests/test_x.py::test_eq - assert [1, 2] == [1, 3]
FAILED tests/test_x.py::test_key - KeyError: 'missing'
2 failed, 1 passed in 0.01s
"""


# --- deterministic Tess summary ----------------------------------------------------


def test_failure_summary_comes_from_pytest_alone() -> None:
    text = pytest_feedback(PYTEST_OUTPUT)
    assert text.startswith("FAILED tests/test_x.py::test_eq")
    assert "2 failed, 1 passed in 0.01s" in text
    assert "### test_eq" in text
    assert ">       assert a == [1, 3]" in text
    assert "E       assert [1, 2] == [1, 3]" in text
    assert "warehouse/x.py:2: KeyError" in text
    assert "E       KeyError: 'missing'" in text
    assert "def test_eq" not in text


def test_failure_summary_is_capped() -> None:
    block = "\n".join(
        [
            f"___ test_{index} ___\n>       assert f({index})\nE       AssertionError: {'x' * 300}\n"
            f"tests/test_big.py:{index}: AssertionError"
            for index in range(60)
        ]
    )
    output = f"===== FAILURES =====\n{block}\n===== short test summary info =====\n"
    output += "\n".join(f"FAILED tests/test_big.py::test_{index} - AssertionError" for index in range(60))
    output += "\n60 failed in 1.00s\n"
    text = pytest_feedback(output)
    assert len(text) <= 4100
    assert "FAILED tests/test_big.py::test_0" in text
    assert "… 40 more" in text
    assert "trimmed" in text


def test_stop_signature_is_test_ids_plus_first_assertion() -> None:
    signature = stop_signature(PYTEST_OUTPUT)
    assert "tests/test_x.py::test_eq" in signature
    assert "tests/test_x.py::test_key" in signature
    assert "assert [1, 2] == [1, 3]" in signature
    assert "KeyError" not in signature.splitlines()[-1]
    moved = PYTEST_OUTPUT.replace("tests/test_x.py:6:", "tests/test_x.py:60:")
    assert stop_signature(moved) == signature
    assert stop_signature(PYTEST_OUTPUT.replace("[1, 3]", "[1, 4]")) != signature


# --- edits ---------------------------------------------------------------------------


def _resolve(path: str) -> str | None:
    return path if path.startswith("warehouse/") else None


def test_edits_apply_in_order(tmp_path: Path) -> None:
    (tmp_path / "warehouse").mkdir()
    (tmp_path / "warehouse" / "a.py").write_text("X = 1\nY = 2\n", encoding="utf-8")
    files, problems = apply_edits(
        tmp_path,
        [
            FileEdit(path="warehouse/a.py", search="X = 1", replace="X = 10"),
            FileEdit(path="warehouse/a.py", search="Y = 2", replace="Y = 20"),
        ],
        _resolve,
    )
    assert problems == []
    assert files[0].content == "X = 10\nY = 20\n"


def test_one_bad_edit_discards_all(tmp_path: Path) -> None:
    (tmp_path / "warehouse").mkdir()
    (tmp_path / "warehouse" / "a.py").write_text("X = 1\nX = 1\n", encoding="utf-8")
    files, problems = apply_edits(
        tmp_path,
        [
            FileEdit(path="warehouse/a.py", search="X = 1", replace="X = 2"),
            FileEdit(path="warehouse/missing.py", search="a", replace="b"),
            FileEdit(path="tests/test_a.py", search="a", replace="b"),
        ],
        _resolve,
    )
    assert files == []
    assert "matches 2 times" in problems[0]
    assert "does not exist yet" in problems[1]
    assert "not writable" in problems[2]


def test_changeset_accepts_edit_aliases() -> None:
    change = ChangeSet.model_validate({"patches": [{"file": "warehouse/a.py", "old": "x", "new": "y"}]})
    assert change.edits == [FileEdit(path="warehouse/a.py", search="x", replace="y")]


class _FactsScript:
    """Mock for every role. ``edits`` decides what Dev sends on the retry."""

    name = "script"
    model = "script"

    def __init__(self, edits: list[dict[str, str]] | None) -> None:
        self.edits = edits
        self.dev_users: list[str] = []

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        root = find_repo_root()
        if request.role == "dev" and request.iteration > 1 and "Plan review" not in request.system:
            self.dev_users.append(request.user)
            if self.edits is not None and len(self.dev_users) == 1:
                content = json.dumps({"summary": "fix", "edits": self.edits})
                return CompletionResponse(
                    content=content, input_tokens=10, output_tokens=10, model="script", cost_usd=0.0
                )
        return MockProvider(root).complete(request)


def _run_facts(tmp_path: Path, provider: object, **options: object) -> SpecReport:
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    from flowsmith.team import run_team

    report, _decisions = asyncio.run(
        run_team(
            load_spec(root / "specs" / "03_facts_and_late_arrivals.md"),
            workspace=workspace,
            policy=load_policy(root / "guardrails.yaml"),
            policy_path=root / "guardrails.yaml",
            provider=provider,  # type: ignore[arg-type]
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
            **options,  # type: ignore[arg-type]
        )
    )
    return report


def test_retry_applies_search_replace_edits(tmp_path: Path) -> None:
    script = _FactsScript(
        [{"path": "warehouse/incremental.py", "search": 'WATERMARK_OP = ">="', "replace": 'WATERMARK_OP = ">"'}]
    )
    report = _run_facts(tmp_path, script)
    assert report.passed
    assert report.dev_attempts == 2
    assert len(script.dev_users) == 1
    assert EDIT_INSTRUCTIONS in script.dev_users[0]


def test_failed_edits_fall_back_to_full_files_once(tmp_path: Path, capsys) -> None:
    script = _FactsScript([{"path": "warehouse/incremental.py", "search": "NOT IN THE FILE", "replace": "x"}])
    report = _run_facts(tmp_path, script)
    printed = capsys.readouterr().out
    assert report.passed
    assert len(script.dev_users) == 2
    assert "did not apply" in script.dev_users[1]
    assert "full contents of every file" in script.dev_users[1]
    assert EDIT_INSTRUCTIONS not in script.dev_users[1]
    assert "1 edit did not apply" in printed


# --- attempt cap ---------------------------------------------------------------------


def test_dev_attempt_cap_stops_the_spec(tmp_path: Path, capsys) -> None:
    report = _run_facts(tmp_path, MockProvider(find_repo_root()), max_dev_attempts=1)
    printed = capsys.readouterr().out
    assert not report.passed
    assert report.stop_reason == "dev_attempts"
    assert report.dev_attempts == 1
    assert "pipeline: stopped at Dev (1 Dev attempts)" in printed


# --- pass cache ----------------------------------------------------------------------


def _passed_report(spec_id: str = "staging_ingest") -> SpecReport:
    return SpecReport(
        id=spec_id,
        title="Stage extracts",
        passed=True,
        iterations=1,
        steps=4,
        cost_usd=0.25,
        tokens=20,
        stop_reason="approved",
        tests_passed=True,
        review_approved=True,
        trace_path="trace.jsonl",
        pr_status="pending",
        mode="live",
        provider="anthropic",
        model="claude-sonnet-5-5",
    )


def test_cache_key_changes_with_models_and_spec(tmp_path: Path) -> None:
    root = find_repo_root()
    staging = load_spec(root / "specs" / "01_staging_ingest.md")
    models = {"dev": "anthropic/claude-sonnet-5-5"}
    first = cache_key(staging, root, models, harness="h1")
    assert first == cache_key(staging, root, dict(models), harness="h1")
    assert first != cache_key(staging, root, {"dev": "anthropic/claude-opus-5-5"}, harness="h1")
    assert first != cache_key(staging, root, models, harness="h2")
    edited = tmp_path / "01_staging_ingest.md"
    edited.write_text(Path(staging.path).read_text(encoding="utf-8") + "\nOne more rule.\n", encoding="utf-8")
    assert first != cache_key(staging.model_copy(update={"path": str(edited)}), root, models, harness="h1")


def test_pass_cache_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "cache" / "live-passes.json"
    cache = PassCache(path)
    assert cache.get("k") is None
    cache.put("k", _passed_report())
    cache.save()
    entry = PassCache(path).get("k")
    assert entry is not None
    report = cached_report(entry)
    assert report.passed
    assert report.stop_reason == "cached_pass"
    assert report.cost_usd == 0.0
    assert report.model == "claude-sonnet-5-5"


def test_live_eval_skips_cached_passes_unless_forced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls: list[list[str]] = []

    async def finished(spec_paths: list[Path], **_kwargs: object) -> tuple[list[SpecReport], Path]:
        ids = [load_spec(path).id for path in spec_paths]
        calls.append(ids)
        pr = tmp_path / "pr.md"
        pr.write_text("pending\n", encoding="utf-8")
        return [_passed_report(spec_id) for spec_id in ids], pr

    monkeypatch.setattr("flowsmith.cli.run_sequence", finished)
    args = [
        "eval",
        "--provider",
        "anthropic",
        "--spec",
        "staging_ingest",
        "--out",
        str(tmp_path / "out"),
        "--snapshot",
        str(tmp_path / "results.json"),
    ]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.stdout
    assert calls == [["staging_ingest"]]
    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.stdout
    assert calls == [["staging_ingest"], []]
    assert "cached_pass" in second.stdout
    payload = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert payload["specs"][0]["stop_reason"] == "cached_pass"
    assert payload["specs"][0]["cost_usd"] == 0.0
    forced = runner.invoke(app, [*args, "--force"])
    assert forced.exit_code == 0, forced.stdout
    assert calls[-1] == ["staging_ingest"]
    changed = runner.invoke(app, [*args, "--dev-model", "claude-sonnet-5-5"])
    assert changed.exit_code == 0, changed.stdout
    assert calls[-1] == ["staging_ingest"]


# --- provider switch and compare -------------------------------------------------------


def test_provider_anthropic_sets_every_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen: dict[str, object] = {}

    async def finished(spec_paths: list[Path], **kwargs: object) -> tuple[list[SpecReport], Path]:
        seen.update(kwargs)
        pr = tmp_path / "pr.md"
        pr.write_text("pending\n", encoding="utf-8")
        return [], pr

    monkeypatch.setattr("flowsmith.cli.run_sequence", finished)
    result = runner.invoke(
        app,
        [
            "eval",
            "--provider",
            "anthropic",
            "--dev-model",
            "claude-sonnet-5-5",
            "--spec",
            "staging_ingest",
            "--out",
            str(tmp_path / "out"),
            "--snapshot",
            str(tmp_path / "results.json"),
            "--max-dev-attempts",
            "2",
            "--budget-tokens",
            "50000",
        ],
    )
    assert result.exit_code == 0, result.stdout
    providers = seen["role_providers"]
    assert isinstance(providers, dict)
    assert {getattr(item, "name", "") for item in providers.values()} == {"anthropic"}
    assert providers["dev"].model == "claude-sonnet-5-5"
    assert providers["riya"].model == "claude-opus-5-5"
    assert seen["max_dev_attempts"] == 2
    assert seen["max_tokens"] == 50000


def _results(provider: str, model: str, rows: list[tuple[str, bool, float]]) -> dict[str, object]:
    return {
        "provider": provider,
        "model": model,
        "specs": [
            {"id": spec, "passed": passed, "cost_usd": cost, "wall_time_s": 10.0, "stop_reason": "approved"}
            for spec, passed, cost in rows
        ],
    }


def test_compare_prints_pass_rate_and_cost_side_by_side(tmp_path: Path) -> None:
    sonnet = _results(
        "anthropic", "claude-sonnet-5-5", [("data_quality", True, 0.30), ("streaming_serving", False, 0.90)]
    )
    claude = _results("anthropic", "claude-opus-5-5", [("data_quality", True, 0.50), ("streaming_serving", True, 1.10)])
    text = compare_results(sonnet, claude, ("a.json", "b.json"))
    assert "anthropic/claude-sonnet-5-5" in text
    assert "anthropic/claude-opus-5-5" in text
    assert "data_quality | pass | 0.3000 | 10.0 | pass | 0.5000 | 10.0" in text
    assert "streaming_serving | fail | 0.9000 | 10.0 | pass | 1.1000 | 10.0" in text
    assert "pass rate | 1/2 | | | 2/2 | |" in text
    assert "total cost_usd | 1.2000 | | | 1.6000 | |" in text
    assert "cost per pass | 1.2000 | | | 0.8000 | |" in text
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    first.write_text(json.dumps(sonnet), encoding="utf-8")
    second.write_text(json.dumps(claude), encoding="utf-8")
    result = runner.invoke(app, ["compare", str(first), str(second)])
    assert result.exit_code == 0, result.stdout
    assert "pass rate | 1/2" in result.stdout
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert runner.invoke(app, ["compare", str(first), str(bad)]).exit_code == 2


# --- truncated Dev replies -----------------------------------------------------------


def test_cut_off_reply_does_not_write_the_broken_file() -> None:
    from flowsmith.edits import drop_cut_files
    from flowsmith.models import FileWrite

    change = ChangeSet(
        files=[
            FileWrite(path="warehouse/a.py", content="def a():\n    return 1\n"),
            FileWrite(path="warehouse/b.py", content="def b(row: dict) ->\n"),
        ]
    )
    kept, notes = drop_cut_files(change, "length")
    assert [item.path for item in kept.files] == ["warehouse/a.py"]
    assert "cut off at the output limit" in notes[0]
    kept, notes = drop_cut_files(change, "stop")
    assert [item.path for item in kept.files] == ["warehouse/a.py"]
    assert "warehouse/b.py line 1: SyntaxError" in notes[0]


def test_syntax_error_leads_the_tess_summary() -> None:
    from flowsmith.plan_gate import contract_summary

    items = [
        "missing fn warehouse.quality.load_rules",
        "ImportError: cannot import name 'load_rules' from 'warehouse.quality' "
        "(SyntaxError: expected ':' (quality.py, line 362))",
    ]
    assert contract_summary(items).startswith("contract failed: SyntaxError: expected ':' (quality.py, line 362)")


def test_cache_reads_do_not_spend_the_token_budget() -> None:
    from flowsmith.loop import Budget, BudgetExceeded

    policy = load_policy(find_repo_root() / "guardrails.yaml").model_copy(update={"max_tokens": 10_000})
    budget = Budget(policy)
    budget.charge(30_000, 1_000, 0.0, cached_input_tokens=28_000)
    assert budget.tokens == 3_000
    assert budget.cached_input_tokens == 28_000
    budget.begin_step(model_call=True)
    budget.charge(9_000, 0, 0.0)
    with pytest.raises(BudgetExceeded):
        budget.begin_step(model_call=True)


def test_a_paid_reply_is_still_written_and_tested_after_the_cap() -> None:
    from flowsmith.loop import Budget, BudgetExceeded

    policy = load_policy(find_repo_root() / "guardrails.yaml").model_copy(update={"max_cost_usd": 1.0})
    budget = Budget(policy)
    budget.begin_step(model_call=True)
    budget.charge(1_000, 1_000, 1.4)
    budget.begin_step()  # writing files and running pytest still happen
    budget.begin_step()
    with pytest.raises(BudgetExceeded, match="cost budget 1.0"):
        budget.begin_step(model_call=True)


def test_interface_tables_keep_columns_that_look_like_table_names() -> None:
    from flowsmith.live import interface_tables

    section = "\n".join(
        [
            "- `error_reject` columns: `batch_id`, `source`, `rule_id`, `status`.",
            "- `late_arriving` columns: `record_key`, `batch_id`, `status`.",
        ]
    )
    tables = dict(interface_tables(section))
    assert tables["error_reject"] == ["batch_id", "source", "rule_id", "status"]
    assert tables["late_arriving"] == ["record_key", "batch_id", "status"]


def test_the_facts_contract_locks_batch_id() -> None:
    from flowsmith.plan_gate import autofix_contract

    spec = load_spec(find_repo_root() / "specs" / "03_facts_and_late_arrivals.md")
    contract = "tables:\n- name: error_reject\n  columns: [source, rule_id]\n"
    fixed, _sigs, table_fixes = autofix_contract(spec.body, contract, spec.id)
    assert table_fixes >= 1
    assert "batch_id" in fixed.split("late_arriving")[0]
