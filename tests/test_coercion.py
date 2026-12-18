"""Structured model output is coerced into the string fields the schema names."""

from __future__ import annotations

import yaml

from flowsmith.loop import Budget, _complete
from flowsmith.models import CompletionRequest, CompletionResponse, DesignDoc, RequirementsDoc
from flowsmith.policy import find_repo_root, load_policy
from flowsmith.tracing import Tracer


class _Script:
    name = "script"
    model = "script"

    def __init__(self) -> None:
        self.users: list[str] = []

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.users.append(request.user)
        if len(self.users) == 1:
            return CompletionResponse(
                content='{"summary": "stage", "grain": 1}',
                input_tokens=1,
                output_tokens=1,
                model="script",
                cost_usd=0,
            )
        return CompletionResponse(
            content=RequirementsDoc(summary="stage", grain="one row per buyer").model_dump_json(),
            input_tokens=1,
            output_tokens=1,
            model="script",
            cost_usd=0,
        )


def test_contract_yaml_dict_is_dumped_and_parses() -> None:
    raw = {
        "summary": "stage",
        "design_md": "",
        "contract_yaml": {
            "modules": [{"path": "warehouse/staging.py", "names": ["stage_all"]}],
            "tables": [],
            "quarantine": "None specified.",
        },
    }
    doc = DesignDoc.model_validate(raw)
    loaded = yaml.safe_load(doc.contract_yaml)
    assert loaded["modules"][0]["path"] == "warehouse/staging.py"
    assert loaded["modules"][0]["names"] == ["stage_all"]
    assert loaded["quarantine"] == "None specified."
    assert loaded["tables"] == []


def test_grain_list_and_dict_become_text() -> None:
    listed = RequirementsDoc.model_validate({"summary": "stage", "grain": ["one row", "per buyer"]})
    assert listed.grain == "one row\nper buyer"
    mapped = RequirementsDoc.model_validate({"summary": "stage", "grain": {"policy": "one row", "buyer": "one row"}})
    assert "policy: one row" in mapped.grain
    assert "buyer: one row" in mapped.grain


def test_validation_error_is_retried_with_the_pydantic_text(tmp_path) -> None:
    provider = _Script()
    tracer = Tracer(tmp_path / "trace.jsonl", "staging_ingest")
    call = _complete(
        provider,  # type: ignore[arg-type]
        tracer,
        Budget(load_policy(find_repo_root() / "guardrails.yaml")),
        CompletionRequest(role="riya", system="s", user="write requirements", scenario="staging_ingest", iteration=1),
        RequirementsDoc,
    )
    assert isinstance(call.parsed, RequirementsDoc)
    assert call.parsed.grain == "one row per buyer"
    assert len(provider.users) == 2
    assert "invalid JSON" in provider.users[1]
    assert "grain" in provider.users[1]
    assert "string_type" in provider.users[1]
