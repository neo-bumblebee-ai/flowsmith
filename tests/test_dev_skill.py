"""Validate-before-write and the dev_build playbook."""

from __future__ import annotations

import asyncio
from pathlib import Path

from flowsmith.dev_skill import (
    contract_module_names,
    dev_playbook_enabled,
    polish,
    render_dev_playbook,
    stub_errors,
    validate_candidate,
)
from flowsmith.evals import load_spec
from flowsmith.lessons import Lessons
from flowsmith.loop import copy_skeleton
from flowsmith.models import ChangeSet, CompletionRequest, CompletionResponse
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider
from flowsmith.role_config import apply_role_overrides, load_role_config
from flowsmith.roles import dev_system
from flowsmith.skills import load_skill

_GOOD = """from pathlib import Path

import duckdb


def connect(db_path: Path) -> duckdb.DuckDBPyConnection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(db_path))
"""

_BAD_IMPORT = """import requests


def connect() -> None:
    return None
"""


def test_validator_rejects_syntax_imports_and_missing_names() -> None:
    assert validate_candidate("warehouse/sqlutil.py", "def (", ["connect"])
    missing = validate_candidate("warehouse/sqlutil.py", _GOOD, ["connect", "ident"])
    assert any("ident" in item for item in missing)
    blocked = validate_candidate("warehouse/sqlutil.py", _BAD_IMPORT, ["connect"])
    assert any("requests" in item for item in blocked)
    assert validate_candidate("warehouse/sqlutil.py", _GOOD, ["connect"]) == []


def test_polish_retries_then_accepts() -> None:
    drafts = iter([_GOOD])

    def revise(path: str, errors: list[str]) -> str:
        del path
        assert any("requests" in item for item in errors)
        return next(drafts)

    content, errors = polish("warehouse/sqlutil.py", _BAD_IMPORT, ["connect"], revise, limit=3)
    assert errors == []
    assert content is not None
    assert "duckdb.connect" in content


def test_changeset_accepts_filename_and_code_aliases() -> None:
    change = ChangeSet.model_validate(
        {
            "summary": "staging",
            "files": [
                {
                    "filename": "warehouse/staging.py",
                    "code": "def stage_all(con, data_dir):\n    return {}\n# implementation here\n",
                }
            ],
        }
    )
    assert change.files[0].path == "warehouse/staging.py"
    assert "implementation here" in change.files[0].content
    stubs = stub_errors(change.files[0].content)
    assert any("implementation here" in item for item in stubs)
    assert any("stage_all" in item for item in stub_errors("def stage_all(con, data_dir):\n    pass\n"))
    assert any("check_schema" in item for item in stub_errors("def check_schema(table, path):\n    ...\n"))
    assert any("TODO" in item for item in stub_errors("def stage_file(con, table, path):\n    return 0  # TODO\n"))
    protocol = "from typing import Protocol\n\nclass Broker(Protocol):\n    def publish(self, topic: str) -> int: ...\n"
    assert stub_errors(protocol) == []
    real = "def connect(db_path):\n    return db_path\n"
    assert stub_errors(real) == []
    stub_file = "def stage_all(con, data_dir):\n    pass\n"
    checked = validate_candidate("warehouse/staging.py", stub_file, ["stage_all"])
    assert any("placeholder" in item or "stub body" in item for item in checked)


def test_playbook_is_rendered_from_the_contract_and_enabled_for_ollama() -> None:
    contract = "modules:\n- path: warehouse/sqlutil.py\n  names: [connect, ident]\n"
    text = render_dev_playbook(contract)
    for heading in (
        "Flowchart",
        "Algorithm",
        "Guardrails",
        "Interface contract",
        "Validate before write",
        "Few-shot skeleton",
    ):
        assert heading in text
    assert "warehouse/sqlutil.py" in text
    assert "flowchart TD" in text
    assert contract_module_names(contract)["warehouse/sqlutil.py"] == ["connect", "ident"]
    assert dev_playbook_enabled("ollama")
    assert dev_playbook_enabled("anthropic", "dev_build")
    assert not dev_playbook_enabled("mock")
    config = apply_role_overrides(load_role_config(find_repo_root() / "flowsmith.toml"), ["dev=ollama"], [])
    assert dev_playbook_enabled(config.roles["dev"].provider, config.roles["dev"].skill)
    system = dev_system(load_skill(find_repo_root() / "skills", "dev"), contract, ["warehouse/**/*.py"])
    assert "run_skill" in system
    spec = (find_repo_root() / "specs" / "01_staging_ingest.md").read_text(encoding="utf-8")
    interface = spec.split("## Interface contract", 1)[1]
    told = dev_system(
        load_skill(find_repo_root() / "skills", "dev"),
        contract,
        ["warehouse/**/*.py"],
        interface,
    )
    assert "con.columns" in told
    assert "DESCRIBE" in told
    assert told.startswith("You must define exactly these names.")
    assert told.index("You must define exactly these names.") < told.index("Write the warehouse")
    assert "stage_file(con, table: str, csv_path: Path" in told
    assert "all_varchar=true" in told
    assert "missing columns" in told
    assert "policyholder_id, name, country_code, updated_at" in told
    assert "Do not rewrite" in told
    assert "staging_ingest" in system
    injected = system + "\n\n" + text
    assert "Validate before write" in injected


def test_invalid_dev_json_is_one_iteration_and_does_not_crash(tmp_path: Path, capsys) -> None:
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    users: list[str] = []

    class Script:
        name = "script"
        model = "script"

        def complete(self, request: CompletionRequest) -> CompletionResponse:
            if request.role == "dev":
                users.append(request.user)
                return CompletionResponse(
                    content="NOT JSON",
                    input_tokens=1,
                    output_tokens=1,
                    model="script",
                    cost_usd=0.0,
                )
            return MockProvider(root).complete(request)

    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml").model_copy(update={"max_iterations": 1})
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
    printed = capsys.readouterr().out
    assert report.passed is False
    assert "Traceback" not in printed
    assert len(users) == 2
    assert "invalid JSON" in users[1]
    assert "pipeline: stopped at" in printed


def test_zero_files_is_retried_once_without_tess_first(tmp_path: Path) -> None:
    root = find_repo_root()
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    roles: list[str] = []

    class Script:
        name = "script"
        model = "script"

        def complete(self, request: CompletionRequest) -> CompletionResponse:
            roles.append(request.role)
            if request.role == "dev" and roles.count("dev") == 1:
                return CompletionResponse(
                    content='{"summary": "", "files": []}',
                    input_tokens=4,
                    output_tokens=2,
                    model="script",
                    cost_usd=0.0,
                )
            if request.role == "dev":
                assert "You returned no files" in request.user
                assert "warehouse/staging.py" in request.user
            return MockProvider(root).complete(request)

    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml").model_copy(update={"max_iterations": 1})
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
    dev_at = [index for index, role in enumerate(roles) if role == "dev"]
    assert dev_at == [dev_at[0], dev_at[0] + 1]
    # Tess's verdict is deterministic: no model call between or after the Dev retries.
    assert "tess" not in roles
    assert report.passed
