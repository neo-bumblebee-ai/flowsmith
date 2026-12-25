"""The six roles, their contracts, and who gets which feedback."""

from __future__ import annotations

from pathlib import Path

import yaml

from flowsmith.evals import load_spec
from flowsmith.live import interface_contract, missing_contract_names, truncate_pytest
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.roles import (
    contract_yaml,
    design_gaps,
    dev_user,
    feedback_route,
    persona_line,
)
from flowsmith.skills import load_skill
from flowsmith.tracing import format_trace


def test_persona_line_matches_the_cli_shape() -> None:
    line = persona_line("ava", "contract written, 3 functions, 2 tables", 812, 0.0011)
    assert line == "Ava (Architect): contract written, 3 functions, 2 tables, 812 tokens, $0.0011"
    timed = persona_line("ava", "contract written, 3 functions, 2 tables", 1914, 0, "ollama", "qwen", seconds=42)
    assert timed.endswith("1914 tokens, $0.0000, 42s")


def test_format_trace_prints_the_persona_line() -> None:
    text = format_trace(
        [
            {
                "run_id": "staging_ingest",
                "step": None,
                "kind": "role",
                "name": "ava",
                "ok": True,
                "detail": {"line": "Ava (Architect): contract written, 3 functions, 2 tables, 812 tokens, $0.0011"},
            }
        ]
    )
    assert "Ava (Architect): contract written, 3 functions, 2 tables, 812 tokens, $0.0011" in text


def test_dev_retry_includes_the_collection_error() -> None:
    failure = truncate_pytest(
        "\n".join(
            [
                "tests/test_staging.py:6: in <module>",
                "    from warehouse.sqlutil import connect",
                "E   ImportError: cannot import name 'connect' from 'warehouse.sqlutil'",
            ]
        )
    )
    user = dev_user("# Design\nStage the files.\n", failure)
    assert "cannot import name 'connect'" in user
    assert "from warehouse.sqlutil import connect" in user
    assert "Tess feedback:" in user
    assert user.startswith("Design:\n")


def test_feedback_routes_design_defects_to_ava_and_code_to_dev() -> None:
    assert feedback_route(design_gap="missing connect", impl_gap="", tests_passed=False, ruff_ok=True) == "ava"
    assert feedback_route(design_gap="", impl_gap="ImportError: connect", tests_passed=False, ruff_ok=True) == "dev"
    assert feedback_route(design_gap="", impl_gap="", tests_passed=False, ruff_ok=True) == "dev"
    assert feedback_route(design_gap="", impl_gap="", tests_passed=True, ruff_ok=False) == "dev"
    assert feedback_route(design_gap="", impl_gap="", tests_passed=True, ruff_ok=True) == "none"


def test_missing_connect_is_reported_before_pytest(tmp_path: Path) -> None:
    module = tmp_path / "warehouse"
    module.mkdir()
    (module / "__init__.py").write_text("", encoding="utf-8")
    (module / "sqlutil.py").write_text("def ident(name: str) -> str:\n    return name\n", encoding="utf-8")
    contract = "modules:\n  - path: warehouse/sqlutil.py\n    names: [connect, ident]\n"
    text = missing_contract_names(tmp_path, contract)
    assert "ImportError: cannot import name 'connect' from 'warehouse.sqlutil'" in text
    assert "from warehouse.sqlutil import connect" in text
    assert "ident" not in text.split("connect", 1)[1].split("from warehouse.sqlutil import connect", 1)[0]


def test_reference_warehouse_matches_every_contract() -> None:
    root = find_repo_root()
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    workspace = root / "examples" / "northwind"
    for path in sorted((root / "specs").glob("*.md")):
        spec = load_spec(path)
        text = contract_yaml(spec.id, spec.body)
        assert design_gaps(spec.body, text, allow) == "", spec.id
        assert "connect" in interface_contract(spec.body) or spec.id != "staging_ingest"
        missing = missing_contract_names(workspace, text)
        assert missing == "", f"{spec.id}: {missing}"


def test_contract_paths_are_full_and_scoped() -> None:
    root = find_repo_root()
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    text = contract_yaml(spec.id, spec.body)
    assert "warehouse/staging.py" in text
    assert "warehouse/sqlutil.py" in text
    assert design_gaps(spec.body, text, allow) == ""
    loaded_ok = yaml.safe_load(text)
    loaded_ok["tables"] = [
        {"name": f"stg_{name}", "columns": ["id"]}
        for name in (
            "policyholders",
            "buyers",
            "credit_limits",
            "policies",
            "products",
            "brokers",
            "countries",
            "currencies",
            "premiums",
            "claims",
            "credit_decisions",
            "exposure_month",
        )
    ]
    assert design_gaps(spec.body, yaml.safe_dump(loaded_ok), allow) == ""
    loaded = yaml.safe_load(text)
    loaded["tables"] = [{"name": f"fact_extra_{index}", "columns": ["id"]} for index in range(12)]
    loaded["modules"].append({"path": "staging.py", "names": ["stage_all"]})
    gap = design_gaps(spec.body, yaml.safe_dump(loaded), allow)
    assert "fact_extra_0" in gap
    assert "fact_extra_11" in gap
    assert "staging.py must be a full path" in gap


def test_role_skill_packs_exist() -> None:
    root = find_repo_root()
    for name in ("riya", "ava", "dev", "tess", "dex", "leo"):
        skill = load_skill(root / "skills", name)
        assert skill.version == "0.1.0"
        assert skill.body
