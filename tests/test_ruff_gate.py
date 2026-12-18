"""Ruff is fixed before Tess. Only unfixable findings go back to Dev."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from flowsmith.catalog import SCENARIOS, read_scenario_files
from flowsmith.evals import load_spec
from flowsmith.lessons import Lessons
from flowsmith.lint import lint_source
from flowsmith.loop import copy_skeleton
from flowsmith.models import ChangeSet, CompletionRequest, CompletionResponse
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider


def test_reference_modules_pass_the_pinned_ruff_config() -> None:
    root = find_repo_root() / "examples" / "northwind" / "warehouse"
    for path in sorted(root.glob("*.py")):
        _fixed, errors = lint_source(f"warehouse/{path.name}", path.read_text(encoding="utf-8"))
        assert errors == [], path.name


def test_lint_source_fixes_an_unused_import_and_reports_a_long_line() -> None:
    dirty = "import os\nimport duckdb\ndef connect(db_path):\n    return duckdb.connect(str(db_path))\n"
    fixed, errors = lint_source("warehouse/sqlutil.py", dirty)
    assert errors == []
    assert "import os" not in fixed
    assert "def connect" in fixed
    long = "def connect(db_path):\n    return db_path\n# " + ("word " * 40) + "\n"
    _text, remaining = lint_source("warehouse/sqlutil.py", long)
    assert any("E501" in item and "sqlutil.py:" in item for item in remaining)


def _files(dirty: str) -> str:
    root = find_repo_root() / "examples" / "northwind"
    files = []
    for path, text in read_scenario_files(root, SCENARIOS["staging_ingest"], 2):
        if path.endswith("sqlutil.py"):
            marker = "from __future__ import annotations\n"
            text = text.replace(marker, marker + dirty, 1)
        files.append({"path": path, "content": text})
    return json.dumps(ChangeSet(summary="staging", files=files).model_dump())


def _run(tmp_path: Path, dev_replies: list[str], iterations: int):
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    replies = list(dev_replies)
    users: list[str] = []

    class Script:
        name = "script"
        model = "script"

        def complete(self, request: CompletionRequest) -> CompletionResponse:
            if request.role == "dev":
                users.append(request.user)
                content = replies.pop(0) if replies else replies_last
                return CompletionResponse(content=content, input_tokens=1, output_tokens=1, model="script", cost_usd=0)
            return MockProvider(root).complete(request)

    replies_last = dev_replies[-1]
    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml").model_copy(update={"max_iterations": iterations})
    report, _decisions = asyncio.run(
        run_team(
            load_spec(root / "specs" / "01_staging_ingest.md"),
            workspace=workspace,
            policy=policy,
            policy_path=root / "guardrails.yaml",
            provider=Script(),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
        )
    )
    return report, users, workspace


def test_lint_dirty_code_passes_tess_after_autofix(tmp_path: Path, capsys) -> None:
    report, _users, workspace = _run(tmp_path, [_files("import os\n")], 1)
    printed = capsys.readouterr().out
    assert report.passed, printed
    assert "import os" not in (workspace / "warehouse" / "sqlutil.py").read_text(encoding="utf-8")
    assert "review approved, tests passed" in printed


def test_unfixable_ruff_is_sent_back_to_dev(tmp_path: Path, capsys) -> None:
    long = "# " + ("word " * 40) + "\n"
    clean = _files("")
    report, users, _workspace = _run(tmp_path, [_files(long), clean], 2)
    printed = capsys.readouterr().out
    assert "E501" in users[1]
    assert "sqlutil.py:" in users[1]
    assert "ruff failed: E501 x1" in printed
    assert report.passed, printed
