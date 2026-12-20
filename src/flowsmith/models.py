"""Shared types for a FlowSmith run."""

from __future__ import annotations

from typing import Any, Literal, get_args, get_origin

import yaml
from pydantic import BaseModel, Field, model_validator

from flowsmith.aliases import canonical_route


def _is_str_annotation(annotation: object) -> bool:
    """True for ``str`` and ``str | None``. Not for ``list[str]`` or ``dict[str, str]``."""
    if annotation is str:
        return True
    origin = get_origin(annotation)
    if origin is list or origin is dict:
        return False
    args = [item for item in get_args(annotation) if item is not type(None)]
    return args == [str]


def _text_from_structure(value: object) -> str:
    """Render a list or dict the way a prose field was supposed to be written."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(part for part in (_text_from_structure(item) for item in value) if part)
    if isinstance(value, dict):
        lines: list[str] = []
        for key, item in value.items():
            rendered = _text_from_structure(item)
            if "\n" in rendered:
                lines.append(f"{key}:\n{rendered}")
            else:
                lines.append(f"{key}: {rendered}")
        return "\n".join(lines)
    return str(value)


def coerce_structured_strings(model: type[BaseModel], data: Any) -> Any:
    """Turn structured model output into the strings the schema asked for.

    ``contract_yaml`` dumped from a dict or list stays valid YAML. Other string
    fields join lists with newlines and render dicts as ``key: value`` lines.
    """
    if not isinstance(data, dict):
        return data
    raw = dict(data)
    for name, field in model.model_fields.items():
        if name not in raw or not _is_str_annotation(field.annotation):
            continue
        value = raw[name]
        if isinstance(value, str) or value is None:
            continue
        if name == "contract_yaml" and isinstance(value, (dict, list)):
            raw[name] = yaml.safe_dump(value, sort_keys=False)
            continue
        if isinstance(value, (dict, list)):
            raw[name] = _text_from_structure(value)
    return raw


class FileWrite(BaseModel):
    path: str
    content: str

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        if not raw.get("path"):
            raw["path"] = raw.get("filename") or raw.get("file") or ""
        if not raw.get("content"):
            code = raw.get("code")
            raw["content"] = code if code is not None else raw.get("body") or raw.get("text") or ""
        return raw


class FileEdit(BaseModel):
    """One search/replace block against a file Dev already wrote."""

    path: str
    search: str
    replace: str

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        if not raw.get("path"):
            raw["path"] = raw.get("filename") or raw.get("file") or ""
        if raw.get("search") is None:
            raw["search"] = raw.get("find") or raw.get("old") or raw.get("before") or ""
        if raw.get("replace") is None:
            value = raw.get("new")
            raw["replace"] = value if value is not None else raw.get("after") or ""
        return raw


class Plan(BaseModel):
    summary: str
    tasks: list[str]
    acceptance: list[str]


class ChangeSet(BaseModel):
    summary: str = ""
    files: list[FileWrite] = Field(default_factory=list)
    edits: list[FileEdit] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        if "summary" not in raw or raw.get("summary") is None:
            raw["summary"] = ""
        files = raw.get("files")
        if not files:
            files = raw.get("changes") or raw.get("file") or raw.get("code_files")
        if isinstance(files, dict):
            files = [files]
        if files is None:
            files = []
        raw["files"] = files
        edits = raw.get("edits") or raw.get("patches") or raw.get("replacements")
        if isinstance(edits, dict):
            edits = [edits]
        raw["edits"] = edits or []
        return raw


class RubricItem(BaseModel):
    criterion: str
    score: int
    max_score: int
    note: str

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class Review(BaseModel):
    approved: bool
    rubric: list[RubricItem]
    requested_changes: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class GuardrailDecision(BaseModel):
    name: str
    fired: bool
    allowed: bool
    reason: str
    iteration: int | None = None


RoleId = Literal[
    "planner",
    "coder",
    "tester",
    "reviewer",
    "riya",
    "ava",
    "dev",
    "tess",
    "dex",
    "leo",
]


class RequirementsDoc(BaseModel):
    summary: str
    business_rules: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    grain: str = ""
    scd: list[str] = Field(default_factory=list)
    dq: list[str] = Field(default_factory=list)
    slas: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class PlanModule(BaseModel):
    path: str
    names: list[str] = Field(default_factory=list)
    signatures: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class PlanTable(BaseModel):
    name: str
    columns: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class ExecutionPlan(BaseModel):
    """Ava's plan. ``contract_yaml`` on the design doc stays the machine section."""

    modules: list[PlanModule] = Field(default_factory=list)
    dependencies: list[PlanModule] = Field(default_factory=list)
    tables: list[PlanTable] = Field(default_factory=list)
    build_order: list[str] = Field(default_factory=list)
    test_approach: str = ""
    deploy: dict[str, str] = Field(default_factory=dict)
    launch: str = ""
    interface: str = ""
    constants: dict[str, Any] = Field(default_factory=dict)
    responses: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class PlanSignoff(BaseModel):
    round: int
    role: str
    verdict: Literal["go", "changes"]
    items: list[str] = Field(default_factory=list)
    tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class PlanVerdict(BaseModel):
    """What a live plan reviewer returns. Tess's check does not use this."""

    verdict: Literal["go", "changes"] = "changes"
    items: list[str] = Field(default_factory=list)


class DesignDoc(BaseModel):
    summary: str
    design_md: str
    contract_yaml: str
    responses: list[str] = Field(default_factory=list)
    plan: ExecutionPlan = Field(default_factory=ExecutionPlan)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        coerced = coerce_structured_strings(cls, data)
        if not isinstance(coerced, dict):
            return coerced
        responses = coerced.get("responses", [])
        if responses is None:
            coerced["responses"] = []
        elif isinstance(responses, str):
            coerced["responses"] = [line.strip() for line in responses.splitlines() if line.strip()]
        elif isinstance(responses, dict):
            coerced["responses"] = [str(item).strip() for item in responses.values() if str(item).strip()]
        return coerced


_APPROVED_TRUE = {"true", "yes", "1", "approved", "pass", "passed"}


def _change_text(item: object) -> str:
    """Normalize a string or ``{file, change}`` object to ``file: text``."""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        file = str(item.get("file") or item.get("path") or "").strip()
        text = str(
            item.get("change")
            or item.get("description")
            or item.get("text")
            or item.get("note")
            or item.get("reason")
            or ""
        ).strip()
        if file and text:
            return f"{file}: {text}"
        return file or text
    return str(item).strip()


def _dev_owned(text: str) -> bool:
    """Tess may not ask Dev to edit the hidden tests."""
    head = text.split(":", 1)[0].strip().replace("\\", "/")
    parts = [part for part in head.split("/") if part]
    return "tests" not in parts and not head.startswith("test_")


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    elif isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return [_change_text(value)] if _change_text(value) else []
    texts = [_change_text(item) for item in value]
    return [item for item in texts if item and _dev_owned(item)]


class TessVerdict(BaseModel):
    approved: bool
    route: Literal["dev", "ava", "none"] = "none"
    notes: list[str] = Field(default_factory=list)
    requested_changes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        approved = raw.get("approved", False)
        if isinstance(approved, str):
            approved = approved.strip().lower() in _APPROVED_TRUE
        elif isinstance(approved, int) and not isinstance(approved, bool):
            approved = approved != 0
        raw["approved"] = bool(approved)
        route = raw.get("route", "none")
        if isinstance(route, str):
            mapped = canonical_route(route)
            if mapped in {"dev", "ava", "none"}:
                raw["route"] = mapped
            else:
                raw["route"] = "none" if raw["approved"] else "dev"
        raw["notes"] = _string_list(raw.get("notes"))
        raw["requested_changes"] = _string_list(raw.get("requested_changes"))
        return raw


CHANGESET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "search": {"type": "string"},
                    "replace": {"type": "string"},
                },
                "required": ["path", "search", "replace"],
            },
        },
    },
    "required": ["summary", "files"],
}


DESIGN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "design_md": {"type": "string"},
        "contract_yaml": {"type": "string"},
    },
    "required": ["summary", "design_md", "contract_yaml"],
}


TESS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "approved": {"type": "boolean"},
        "route": {"type": "string", "enum": ["dev", "ava", "none"]},
        "notes": {"type": "array", "items": {"type": "string"}},
        "requested_changes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["approved", "route", "notes", "requested_changes"],
}


class DeployDoc(BaseModel):
    branch: str
    commit_message: str
    version: str
    ddl: str
    pr_summary: str

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class LaunchDoc(BaseModel):
    decision: Literal["go", "no-go"]
    summary: str
    checklist: list[str] = Field(default_factory=list)
    row_count: int = 0
    dq_ok: bool = False
    idempotent: bool = False

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        return coerce_structured_strings(cls, data)


class CompletionRequest(BaseModel):
    role: RoleId
    system: str
    user: str
    scenario: str
    iteration: int
    hints: dict[str, Any] = Field(default_factory=dict)
    max_output_tokens: int | None = None
    response_schema: dict[str, Any] | None = None


class CompletionResponse(BaseModel):
    content: str
    input_tokens: int
    output_tokens: int
    model: str
    cost_usd: float
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    finish_reason: str = ""


class SpecDoc(BaseModel):
    id: str
    title: str
    skills: list[str]
    sample_sql: str
    body: str
    path: str


class SpecReport(BaseModel):
    id: str
    title: str
    passed: bool
    iterations: int
    steps: int
    cost_usd: float
    tokens: int
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    wall_time_s: float = 0.0
    provider: str = ""
    model: str = ""
    role_models: dict[str, str] = Field(default_factory=dict)
    dev_attempts: int = 0
    tests_visible: bool = False
    stop_reason: str
    tests_passed: bool
    review_approved: bool
    trace_path: str
    pr_status: str
    mode: str = "replay"
    stopped_role: str = ""
    grade_summary: str = ""
