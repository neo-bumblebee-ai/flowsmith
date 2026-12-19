"""Plan review findings, the plan cap, and the text Dev sees on a retry."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from flowsmith.evals import load_spec, write_failure_digest
from flowsmith.lessons import Lessons
from flowsmith.loop import Budget, BudgetExceeded, copy_skeleton
from flowsmith.models import CompletionRequest, CompletionResponse, DesignDoc, PlanSignoff, SpecReport
from flowsmith.plan_gate import (
    autofix_contract,
    code_findings,
    contract_summary,
    dev_retry_detail,
    failure_signature,
    interface_rejection,
    item_covered_by_lock,
    item_out_of_scope,
    locked_interface_text,
    materialize_plan,
    plan_feedback,
    plan_findings,
    pytest_feedback,
    review_checklist,
    seeded_call_hint,
)
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.providers import MockProvider
from flowsmith.roles import (
    contract_counts,
    contract_yaml,
    load_role_skill,
    persona_line,
    plan_review_prompt,
    tess_action,
)


def test_autofix_repairs_a_wrong_signature_and_adds_a_missing_function() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    text = contract_yaml(spec.id, spec.body)
    broken = text.replace("(db_path: Path)", "(path)", 1)
    loaded = yaml.safe_load(broken)
    for module in loaded["modules"]:
        if module["path"].endswith("staging.py"):
            module["names"] = [name for name in module["names"] if name != "stage_all"]
            module["signatures"] = [line for line in module["signatures"] if "stage_all(" not in line]
            module["names"].append("helper_fn")
            module["signatures"].append("`helper_fn(x: int) -> int`")
    broken = yaml.safe_dump(loaded)
    fixed, signatures, tables = autofix_contract(spec.body, broken, spec.id)
    assert signatures >= 2
    assert tables == 0
    again = yaml.safe_load(fixed)
    staging = next(module for module in again["modules"] if module["path"].endswith("staging.py"))
    assert "stage_all" in staging["names"]
    assert "helper_fn" in staging["names"]
    assert any("(db_path: Path)" in line for module in again["modules"] for line in module["signatures"])
    findings = plan_findings(spec.body, fixed, allow)
    assert not any("helper_fn" in item for item in findings)
    assert not any(item.startswith("sig mismatch connect") for item in findings)
    assert not any("missing fn" in item and item.endswith("stage_all") for item in findings)
    raw_findings = plan_findings(spec.body, broken, allow)
    mismatch = next(item for item in raw_findings if item.startswith("sig mismatch connect"))
    assert "expected" in mismatch and "actual" in mismatch
    feedback = plan_feedback(raw_findings)
    assert "expected" in feedback and "actual" in feedback
    assert "not autofixed" in feedback


def test_locked_interface_includes_stage_all_for_later_specs() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "02_conformed_dimensions.md")
    text = locked_interface_text(spec)
    assert "stage_all(con, data_dir: Path)" in text
    assert "Do not retype them" in text


def test_signature_mismatch_names_expected_and_actual() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    text = contract_yaml(spec.id, spec.body)
    broken = text.replace("(con, data_dir: Path)", "(con)", 1)
    findings = plan_findings(spec.body, broken, load_policy(root / "guardrails.yaml").allow_write_globs)
    mismatch = next(item for item in findings if item.startswith("sig mismatch stage_all:"))
    assert "expected (con, data_dir: Path) -> dict[str, int]" in mismatch
    assert "actual (con)" in mismatch
    assert contract_summary(findings).startswith("contract failed: sig mismatch stage_all")


def test_missing_function_and_table_are_named() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "04_credit_and_snapshots.md")
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    text = contract_yaml(spec.id, spec.body)
    dropped = text.replace("build_snapshots", "build_other", 1)
    findings = plan_findings(spec.body, dropped, allow)
    assert any(item.startswith("missing fn ") and item.endswith("build_snapshots") for item in findings)
    dims = load_spec(root / "specs" / "02_conformed_dimensions.md")
    loaded = yaml.safe_load(contract_yaml(dims.id, dims.body))
    dropped_table = loaded["tables"].pop(0)
    table_findings = plan_findings(dims.body, yaml.safe_dump(loaded), allow)
    assert f"missing table {dropped_table['name']}" in table_findings
    kept = yaml.safe_load(contract_yaml(dims.id, dims.body))
    column = kept["tables"][1]["columns"].pop(0)
    table_name = kept["tables"][1]["name"]
    column_findings = plan_findings(dims.body, yaml.safe_dump(kept), allow)
    assert f"missing table {table_name} column {column}" in column_findings


def test_autofix_locks_classes_methods_and_caps_helpers() -> None:
    root = find_repo_root()
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    spec = load_spec(root / "specs" / "07_streaming_serving.md")
    fixed, _signatures, _tables = autofix_contract(spec.body, "modules: []\ntables: []\n", spec.id)
    loaded = yaml.safe_load(fixed)
    names = {name for module in loaded["modules"] for name in module["names"]}
    for required in (
        "Checkpoint",
        "ServingStore",
        "KafkaBroker",
        "postgres_dsn",
        "publish_demo",
        "consume_available",
        "FakeBroker.publish",
        "Checkpoint.save",
        "ServingStore.claims_on",
        "KafkaBroker.read_from",
        "PostgresServing.upsert_decision",
    ):
        assert required in names, required
    signatures = "\n".join(sig for module in loaded["modules"] for sig in module["signatures"])
    assert "Checkpoint(path: Path)" in signatures
    assert "postgres_dsn() -> str | None" in signatures
    assert 'publish_demo(broker, topic: str = "northwind.events") -> int' in signatures
    assert plan_findings(spec.body, fixed, allow, spec.id) == []
    assert code_findings(root / "examples" / "northwind", spec.body, fixed, spec.id) == []

    staging = load_spec(root / "specs" / "01_staging_ingest.md")
    staged = yaml.safe_load(contract_yaml(staging.id, staging.body))
    for module in staged["modules"]:
        if module["path"] == "warehouse/staging.py":
            module["names"] = list(module["names"]) + [f"helper_{index}" for index in range(20)]
            module["signatures"] = list(module["signatures"]) + [f"`helper_{index}()`" for index in range(20)]
    trimmed, signature_fixes, _table_fixes = autofix_contract(staging.body, yaml.safe_dump(staged), staging.id)
    helpers = [
        name
        for module in yaml.safe_load(trimmed)["modules"]
        if module["path"] == "warehouse/staging.py"
        for name in module["names"]
        if name.startswith("helper_")
    ]
    assert len(helpers) == 15
    assert signature_fixes >= 5
    assert plan_findings(staging.body, trimmed, allow, staging.id) == []


def test_autofix_keeps_prior_tables_and_drops_invented_ones() -> None:
    root = find_repo_root()
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    spec = load_spec(root / "specs" / "04_credit_and_snapshots.md")
    loaded = yaml.safe_load(contract_yaml(spec.id, spec.body))
    loaded["tables"].extend(
        [
            {"name": "error_reject", "columns": ["batch_id", "source"]},
            {"name": "late_arriving", "columns": ["record_key", "status"]},
            {"name": "fact_extra_0", "columns": ["id"]},
        ]
    )
    fixed, _signatures, table_fixes = autofix_contract(spec.body, yaml.safe_dump(loaded), spec.id)
    names = {table["name"] for table in yaml.safe_load(fixed)["tables"]}
    assert "error_reject" in names
    assert "late_arriving" in names
    assert "fact_extra_0" not in names
    assert table_fixes >= 1
    findings = plan_findings(spec.body, fixed, allow, spec.id)
    assert not any("invented table" in item for item in findings)
    quality = load_spec(root / "specs" / "05_data_quality.md")
    quality_loaded = yaml.safe_load(contract_yaml(quality.id, quality.body))
    quality_loaded["tables"].append({"name": "late_arriving", "columns": ["record_key"]})
    kept, _signatures, _tables = autofix_contract(quality.body, yaml.safe_dump(quality_loaded), quality.id)
    assert "late_arriving" in {table["name"] for table in yaml.safe_load(kept)["tables"]}
    assert plan_findings(quality.body, kept, allow, quality.id) == []


def test_invented_table_still_fails_and_reference_plans_pass() -> None:
    root = find_repo_root()
    allow = load_policy(root / "guardrails.yaml").allow_write_globs
    workspace = root / "examples" / "northwind"
    for path in sorted((root / "specs").glob("*.md")):
        spec = load_spec(path)
        text = contract_yaml(spec.id, spec.body)
        assert plan_findings(spec.body, text, allow) == [], spec.id
        assert code_findings(workspace, spec.body, text, spec.id) == [], spec.id
    staging = load_spec(root / "specs" / "01_staging_ingest.md")
    loaded = yaml.safe_load(contract_yaml(staging.id, staging.body))
    loaded["tables"].append({"name": "fact_extra_0", "columns": ["id"]})
    findings = plan_findings(staging.body, yaml.safe_dump(loaded), allow)
    assert any("fact_extra_0" in item for item in findings)


def test_code_check_cites_the_plan_signature(tmp_path: Path) -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "02_conformed_dimensions.md")
    warehouse = tmp_path / "warehouse"
    warehouse.mkdir()
    (warehouse / "__init__.py").write_text("", encoding="utf-8")
    (warehouse / "staging.py").write_text("def stage_all(con):\n    return {}\n", encoding="utf-8")
    (warehouse / "dims.py").write_text("def build_dimensions(con):\n    return None\n", encoding="utf-8")
    text = contract_yaml(spec.id, spec.body)
    findings = code_findings(tmp_path, spec.body, text, spec.id)
    mismatch = next(item for item in findings if "sig mismatch stage_all" in item)
    assert "expected (con, data_dir: Path) -> dict[str, int]" in mismatch
    assert "actual (con)" in mismatch
    action = tess_action("dev", impl_gap=mismatch, tests_passed=True, contract_note=contract_summary(findings))
    assert action.startswith("sent back to Dev, contract failed:")
    assert "sig mismatch stage_all" in action


def test_pytest_feedback_keeps_the_tail_of_a_long_failure() -> None:
    head = "noise\n" * 2000
    tail = (
        "warehouse/staging.py:90: AttributeError: no attribute 'columns'\n"
        "E   AttributeError\n"
        "FAILED tests/test_staging.py::test_columns - AttributeError"
    )
    text = pytest_feedback(head + tail)
    assert len(text) <= 4020
    assert "no attribute 'columns'" in text
    assert "FAILED tests/test_staging.py::test_columns" in text


def test_pytest_retry_text_keeps_the_node_id_and_the_error_line() -> None:
    sample = "\n".join(
        [
            "F",
            "=================================== FAILURES ===================================",
            "____________ test_premium_surrogate_lookup_uses_the_effective_version ____________",
            "E   AssertionError: assert ('GB', 'BR001') == ('US', 'BR001')",
            "=========================== short test summary info ============================",
            "FAILED tests/test_facts.py::test_premium_surrogate_lookup_uses_the_effective_version - AssertionError",
            "ERROR tests/test_facts.py",
        ]
    )
    text = pytest_feedback(sample)
    detail = dev_retry_detail(
        denial_text="",
        impl_gap="",
        gap="",
        tests_passed=False,
        pytest_text=sample,
        ruff_ok=True,
        ruff_text="",
    )
    assert "tests/test_facts.py::test_premium_surrogate_lookup_uses_the_effective_version" in text
    assert "E   AssertionError: assert ('GB', 'BR001') == ('US', 'BR001')" in text
    assert text in detail


def test_failure_digest_includes_dev_files_trimmed_to_300_lines(tmp_path: Path) -> None:
    dev = tmp_path / "facts_and_late_arrivals" / "artifacts" / "dev" / "warehouse"
    dev.mkdir(parents=True)
    body = "\n".join(f"line {index}" for index in range(320)) + "\n"
    (dev / "facts.py").write_text(body, encoding="utf-8")
    report = SpecReport(
        id="facts_and_late_arrivals",
        title="facts",
        passed=False,
        iterations=8,
        steps=1,
        cost_usd=0,
        tokens=0,
        stop_reason="budget_iterations",
        tests_passed=False,
        review_approved=False,
        trace_path="",
        pr_status="not_opened",
    )
    path = write_failure_digest(tmp_path, [report])
    text = path.read_text(encoding="utf-8")
    assert "### warehouse/facts.py" in text
    assert "line 299" in text
    assert "line 300" not in text
    assert "…(trimmed)" in text


def test_seeded_traceback_names_the_caller_and_forbids_edits() -> None:
    output = "\n".join(
        [
            'File "warehouse/facts.py", line 40, in load_premiums',
            "    lookup_as_of(con, table)",
            'File "warehouse/dims.py", line 158, in lookup_as_of',
            'E   BinderException: column "effective_from" not found',
            "FAILED tests/test_facts.py::test_lookup",
        ]
    )
    hint = seeded_call_hint(output, {"warehouse/dims.py"}, {"warehouse/facts.py"})
    assert "the error is raised in seeded code" in hint
    assert "Do not edit seeded files." in hint
    assert "Calling frame: warehouse/facts.py:40." in hint
    assert "Seeded frame: warehouse/dims.py:158." in hint
    assert seeded_call_hint(output, set(), {"warehouse/facts.py"}) == ""


def test_repeated_failure_signature_ignores_the_hint() -> None:
    raw = "FAILED tests/test_streaming.py::test_publish\nE   AssertionError: assert 3 == 7"
    output = 'File "warehouse/dims.py", line 158, in lookup\n' + raw
    hint = seeded_call_hint(output, {"warehouse/dims.py"}, {"warehouse/streaming.py"})
    assert hint.startswith("the error is raised in seeded code")
    assert failure_signature(raw) == failure_signature(hint + "\n" + raw)
    assert failure_signature(raw) != failure_signature("E   AssertionError: assert 1 == 5")


def test_timeout_is_attributed_to_the_role_whose_call_failed(tmp_path: Path, capsys) -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")

    class SlowAva(MockProvider):
        def complete(self, request: CompletionRequest) -> CompletionResponse:
            if request.role == "ava":
                raise TimeoutError("timed out")
            return super().complete(request)

    from flowsmith.team import run_team

    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    report, _decisions = asyncio.run(
        run_team(
            spec,
            workspace=workspace,
            policy=load_policy(root / "guardrails.yaml"),
            policy_path=root / "guardrails.yaml",
            provider=SlowAva(root),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
        )
    )
    printed = capsys.readouterr().out
    assert "pipeline: stopped at Ava (TimeoutError: timed out)" in printed
    assert "stopped at Riya" not in printed
    assert report.stopped_role == "Ava"
    assert "requirements written" in printed
    assert "tokens, $0.0000, " in printed


def test_plan_cap_stops_before_dev(tmp_path: Path, capsys) -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    # Signature and table defects are repaired in place. A contract that is still
    # over the character cap after that repair is what stops the plan.
    oversized = yaml.safe_dump(
        {"modules": [], "tables": [{"name": "fact_extra_0", "columns": ["id"]}], "notes": "x" * 30000}
    )
    bad = DesignDoc(
        summary="bad",
        design_md="# Design\n",
        contract_yaml=oversized,
    ).model_dump_json()
    calls: list[str] = []

    class Script(MockProvider):
        def complete(self, request: CompletionRequest) -> CompletionResponse:
            calls.append(request.role)
            if request.role == "ava":
                return CompletionResponse(content=bad, input_tokens=1, output_tokens=1, model="script", cost_usd=0)
            return super().complete(request)

    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml").model_copy(update={"plan_max_rounds": 2, "max_iterations": 3})
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    report, _decisions = asyncio.run(
        run_team(
            spec,
            workspace=workspace,
            policy=policy,
            policy_path=root / "guardrails.yaml",
            provider=Script(root),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
        )
    )
    printed = capsys.readouterr().out
    assert "dev" not in calls
    assert report.passed is False
    assert report.stop_reason == "plan_iterations"
    assert report.stopped_role == "Ava"
    assert "pipeline: stopped at Ava (plan cap)" in printed
    assert "invented table fact_extra_0" not in printed
    assert "over the" in printed
    assert "plan autofix:" in printed
    assert "plan approved" not in printed
    contract = (tmp_path / "workspace" / "contract.yaml").read_text(encoding="utf-8")
    assert "fact_extra_0" not in contract


def test_mock_plan_round_is_five_go_without_a_dev_call_before_approval(tmp_path: Path, capsys) -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    from flowsmith.team import run_team

    policy = load_policy(root / "guardrails.yaml")
    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    report, _decisions = asyncio.run(
        run_team(
            spec,
            workspace=workspace,
            policy=policy,
            policy_path=root / "guardrails.yaml",
            provider=MockProvider(root),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
        )
    )
    printed = capsys.readouterr().out
    assert report.passed, printed
    assert printed.count("plan go") == 5
    assert "plan approved: 5/5 go after 1 rounds" in printed
    assert "Tess (Code Reviewer and Tester, deterministic/plan-check): plan go" in printed
    assert (tmp_path / "out" / "artifacts" / "plan" / "plan.yaml").is_file()
    assert (tmp_path / "out" / "artifacts" / "plan" / "signoffs.jsonl").is_file()
    dex = persona_line("dex", "deploy plan written, 1 file", 10, 0, "mock", "mock")
    assert "Dex (Deploy/CI-CD, mock/mock)" in dex


def test_dex_title_is_deploy() -> None:
    line = persona_line("dex", "deploy plan written", 4, 0, "ollama", "qwen2.5-coder:14b")
    assert "Dex (Deploy/CI-CD, ollama/qwen2.5-coder:14b)" in line
    assert "Data Engineer" not in line


def test_stage_all_dependency_is_on_the_dimensions_plan() -> None:
    from flowsmith.plan_gate import materialize_plan

    root = find_repo_root()
    spec = load_spec(root / "specs" / "02_conformed_dimensions.md")
    plan = materialize_plan(spec, contract_yaml(spec.id, spec.body))
    paired = [
        (name, sig) for module in plan.dependencies for name, sig in zip(module.names, module.signatures, strict=True)
    ]
    assert any(name == "stage_all" and "data_dir: Path" in sig for name, sig in paired)
    assert all(module.path != "warehouse/staging.py" for module in plan.modules)


def test_reviewers_see_the_full_plan_and_schema_contents() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    assert load_policy(root / "guardrails.yaml").plan_max_rounds == 3
    interface = locked_interface_text(spec)
    plan = materialize_plan(spec, contract_yaml(spec.id, spec.body))
    schemas = plan.constants["warehouse/staging.py"]["SCHEMAS"]
    assert list(schemas) == [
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
    ]
    assert schemas["policyholders"] == ["policyholder_id", "name", "country_code", "updated_at"]
    assert schemas["exposure_month"][-1] == "over_limit_flag"
    assert "policyholders" in interface and "exposure_month" in interface
    requirements = ("stage every extract " * 200) + "REQ_END"
    dumped = yaml.safe_dump(plan.model_dump(), sort_keys=False)
    dumped += "\n" + ("pad the plan so a 4000 character cut would drop the ending. " * 80)
    dumped += "\nEND_OF_PLAN"
    _system, user = plan_review_prompt(
        "dev",
        load_role_skill(root / "skills", "dev"),
        dumped,
        requirements,
        "# Design\nRe-read the synthetic extract and verify the counts.\n",
        ["The extract is re-read after staging."],
    )
    assert "REQ_END" in user
    assert "END_OF_PLAN" in user
    assert "over_limit_flag" in user
    assert "Re-read the synthetic extract" in user
    assert "1. The extract is re-read after staging." in user
    assert len(user) > 4000
    fixed, _signatures, _tables = autofix_contract(spec.body, "constants: {SCHEMAS: {policyholders: [id]}}\n", spec.id)
    assert yaml.safe_load(fixed)["constants"]["warehouse/staging.py"]["SCHEMAS"] == schemas


def test_review_checklist_is_numbered_and_locked_items_do_not_block() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    leo = "how the synthetic source extract is re-read and the counts verified after staging"
    dev = "SCHEMAS must be defined with all 12 entities. The provided plan cuts off the list and omits several entries."
    text = review_checklist(
        [
            PlanSignoff(round=1, role="leo", verdict="changes", items=[leo]),
            PlanSignoff(round=1, role="tess", verdict="go", items=[]),
            PlanSignoff(round=1, role="dev", verdict="changes", items=[dev]),
        ]
    )
    assert "responses" in text
    assert text.splitlines()[2] == f"1. [Leo] {leo}"
    assert text.splitlines()[3] == f"2. [Dev] {dev}"
    interface = locked_interface_text(spec)
    assert item_covered_by_lock(dev, spec.body, interface)
    assert not item_covered_by_lock(leo, spec.body, interface)


def _run_scripted_ava(tmp_path: Path, replies: list[str]) -> tuple[list[str], str]:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    pending = list(replies)

    class Script(MockProvider):
        def complete(self, request: CompletionRequest) -> CompletionResponse:
            if request.role == "ava":
                content = pending.pop(0)
                users.append(request.user)
                return CompletionResponse(content=content, input_tokens=1, output_tokens=1, model="script", cost_usd=0)
            return super().complete(request)

    users: list[str] = []
    from flowsmith.team import run_team

    workspace = tmp_path / "workspace"
    copy_skeleton(root / "examples" / "northwind", workspace)
    asyncio.run(
        run_team(
            spec,
            workspace=workspace,
            policy=load_policy(root / "guardrails.yaml"),
            policy_path=root / "guardrails.yaml",
            provider=Script(root),
            skills_dir=root / "skills",
            lessons=Lessons(tmp_path / "lessons.md", "# Lessons\n"),
            out_dir=tmp_path / "out",
            reference=root / "examples" / "northwind",
            live=False,
            max_output_tokens=256,
        )
    )
    return users, (workspace / "contract.yaml").read_text(encoding="utf-8")


def test_empty_contract_is_filled_from_the_locked_interface(tmp_path: Path, capsys) -> None:
    empty = DesignDoc(summary="empty", design_md="# Design\n", contract_yaml="").model_dump_json()
    _users, contract = _run_scripted_ava(tmp_path, [empty])
    printed = capsys.readouterr().out
    assert "plan autofix: filled empty contract" in printed
    assert "plan approved" in printed
    assert "stage_all" in contract
    assert "policyholders" in contract
    assert "exposure_month" in contract


def test_invalid_contract_yaml_is_retried_then_replaced(tmp_path: Path, capsys) -> None:
    bad = DesignDoc(
        summary="prose stays",
        design_md="# Design\nKeep this prose.\n",
        contract_yaml="modules:\n  - path: warehouse/staging.py\n\tnames: [ident]\n",
    ).model_dump_json()
    users, contract = _run_scripted_ava(tmp_path, [bad, bad])
    printed = capsys.readouterr().out
    assert len(users) == 2
    assert "invalid YAML" in users[1]
    assert "while scanning for the next token" in users[1]
    assert "plan autofix: replaced invalid contract" in printed
    assert "plan approved" in printed
    assert "stage_all" in contract
    assert "Keep this prose" in (tmp_path / "out" / "artifacts" / "design.md").read_text(encoding="utf-8")


def test_an_empty_mapping_is_seeded_with_locked_functions() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    fixed, _signatures, _tables = autofix_contract(spec.body, "{}\n", spec.id)
    functions, _table_count = contract_counts(fixed)
    assert functions >= 7
    assert "SCHEMAS" in fixed


def test_schema_evolution_is_out_of_scope_and_a_reread_is_not() -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "01_staging_ingest.md")
    interface = locked_interface_text(spec)
    assert item_out_of_scope("Add handle_schema_evolution for schema evolution", spec.body, interface)
    leo = "how the synthetic source extract is re-read and the counts verified after staging"
    assert not item_out_of_scope(leo, spec.body, interface)


def test_plan_tokens_do_not_spend_the_build_budget() -> None:
    policy = load_policy(find_repo_root() / "guardrails.yaml").model_copy(
        update={"max_tokens": 100, "plan_token_budget": 50}
    )
    budget = Budget(policy)
    budget.phase = "plan"
    budget.begin_step(model_call=True)
    budget.charge(40, 20, 0)
    with pytest.raises(BudgetExceeded, match="plan token budget 50"):
        budget.begin_step(model_call=True)
    assert budget.tokens == 0
    build = Budget(policy)
    build.phase = "plan"
    build.begin_step()
    build.charge(20, 10, 0)
    build.phase = "build"
    build.begin_step()
    build.charge(30, 10, 0)
    assert build.plan_tokens == 30
    assert build.tokens == 40


def test_missing_locked_function_includes_the_full_interface(tmp_path: Path) -> None:
    root = find_repo_root()
    spec = load_spec(root / "specs" / "02_conformed_dimensions.md")
    warehouse = tmp_path / "warehouse"
    warehouse.mkdir()
    (warehouse / "__init__.py").write_text("", encoding="utf-8")
    (warehouse / "dims.py").write_text("def other() -> None:\n    return None\n", encoding="utf-8")
    text = contract_yaml(spec.id, spec.body)
    message, items = interface_rejection(tmp_path, spec, text)
    assert "You must define exactly these names" in message
    assert "build_dimensions" in message
    assert any("build_dimensions" in item for item in items)


def test_reviewer_items_must_cite_the_spec_or_interface_to_block() -> None:
    from flowsmith.plan_gate import cited_names, item_grounded

    root = find_repo_root()
    spec = load_spec(root / "specs" / "05_data_quality.md")
    interface = locked_interface_text(spec)
    real = "The plan's modules list has no entry for dq/rules.yaml, which the spec says this change adds."
    style = "The deploy block has no commit summary. Add a one-line commit summary for the branch."
    assert "dq/rules.yaml" in cited_names(real)
    assert item_grounded(real, spec.body, interface)
    assert not item_grounded(style, spec.body, interface)
    assert item_grounded("Set `WATERMARK_OP` per the lock.", "WATERMARK_OP = '>'", "")
