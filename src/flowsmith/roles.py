"""Named personas, their prompts, and the contract artifact Ava owns."""

from __future__ import annotations

from pathlib import Path

import yaml

from flowsmith.guardrails import glob_match
from flowsmith.live import contract_files, declared_tables, interface_contract, interface_tables, module_ownership
from flowsmith.models import (
    DeployDoc,
    DesignDoc,
    LaunchDoc,
    RequirementsDoc,
    SpecDoc,
    TessVerdict,
)
from flowsmith.skills import Skill, load_skill

PERSONAS: dict[str, tuple[str, str]] = {
    "riya": ("Riya", "Requirements Analyst"),
    "ava": ("Ava", "Architect"),
    "dev": ("Dev", "Developer"),
    "tess": ("Tess", "Code Reviewer and Tester"),
    "dex": ("Dex", "Deploy/CI-CD"),
    "leo": ("Leo", "Production Launch Lead"),
}

# Completion-token caps inside the run cap. Dev uses the caller's cap.
ROLE_OUTPUT_CAP = {
    "riya": 1024,
    "ava": 1536,
    "tess": 512,
    "dex": 512,
    "leo": 512,
}

_LAYERS = {
    "staging_ingest": ["staging"],
    "conformed_dimensions": ["staging", "dims"],
    "facts_and_late_arrivals": ["staging", "dims", "facts"],
    "credit_and_snapshots": ["dims", "facts"],
    "data_quality": ["dq", "dims", "facts"],
    "operate_and_correct": ["staging", "dq", "facts"],
    "streaming_serving": ["dq", "serving"],
    "scd2_merge": ["dims"],
    "schema_drift": ["staging"],
    "cdc_dedupe": ["facts"],
    "daily_load": ["staging", "dims", "facts", "dq"],
    "reporting": ["facts", "dq"],
    "earned_premium": ["facts", "dq"],
    "scd2_backdated": ["dims", "facts"],
    "loss_triangle": ["facts"],
}

_JSON = "Reply with one JSON object and no markdown fence."

DUCKDB_CHEATSHEET = """
## DuckDB Python API
There is no connection.columns attribute. A call to con.columns raises AttributeError.
Column names come from con.execute("DESCRIBE table").fetchall(),
from PRAGMA table_info('table'), or from con.execute(sql).description (entry[0] is the name).
Rows come from .fetchall() and .fetchone(). A single count is fetchone()[0].
Load a CSV with read_csv_auto(path, header=true, all_varchar=true) inside con.execute.
Bind parameters with ? and a list: con.execute("DELETE FROM t WHERE id = ?", [value]).
Open a file with duckdb.connect(str(path)). Paths are pathlib.Path.
Wrap a str in Path before /: Path(directory) / name. str / str raises TypeError.
Read YAML with yaml.safe_load(path.read_text(encoding="utf-8")).
Do not invent connection methods.
""".strip()


def persona_line(
    role: str,
    action: str,
    tokens: int,
    cost: float,
    provider: str = "",
    model: str = "",
    seconds: float | None = None,
    cached: int | None = None,
) -> str:
    """Trace line naming the role and, when known, its provider, model, and wall time."""
    name, title = PERSONAS[role]
    who = f"{name} ({title}"
    if provider or model:
        who += f", {provider}/{model}" if provider and model else f", {provider or model}"
    who += ")"
    line = f"{who}: {action}, {tokens} tokens, ${cost:.4f}"
    if cached is not None:
        line += f", cached={cached}"
    if seconds is not None:
        line += f", {max(0, round(seconds))}s"
    return line


def output_cap(role: str, dev_cap: int) -> int:
    if role == "dev":
        return dev_cap
    return ROLE_OUTPUT_CAP[role]


def load_role_skill(skills_dir: Path, role: str) -> Skill:
    return load_skill(skills_dir, role)


def _system(role: str, skill: Skill, task: str) -> str:
    name, title = PERSONAS[role]
    return (
        f"You are {name}, the {title} in FlowSmith. {task} "
        "The data is synthetic and the insurer is fictional. Do not invent credentials or call the network. "
        f"{_JSON}\n\n"
        f"## {skill.name} v{skill.version}\n{skill.body.strip()}"
    )


def module_signatures(section: str) -> dict[str, list[str]]:
    """Full interface bullets, including arguments, defaults, and return types."""
    current: str | None = None
    found: dict[str, list[str]] = {}
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            found.setdefault(current, [])
            continue
        if current and line.startswith("- `"):
            found[current].append(line[2:].strip())
    return found


def contract_yaml(spec_id: str, body: str) -> str:
    """Machine-readable contract. Names come from the spec's interface section, not from test code."""
    section = interface_contract(body)
    files = contract_files(section)
    tables = interface_tables(section)
    signatures = module_signatures(section)
    payload = {
        "modules": [
            {"path": path, "names": names, "signatures": signatures.get(path, [])} for path, names in files.items()
        ],
        "tables": [{"name": name, "columns": columns} for name, columns in tables],
        "layers": _LAYERS.get(spec_id, ["staging", "dq", "dims", "facts", "serving"]),
        "restart": "Re-runs upsert by business key or resume from the last successful step.",
        "quarantine": "Rows that fail a blocking rule land in error_reject and are not loaded.",
    }
    return yaml.safe_dump(payload, sort_keys=False)


def contract_counts(text: str) -> tuple[int, int]:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        return 0, 0
    functions = 0
    for module in data.get("modules") or []:
        if isinstance(module, dict):
            functions += len(module.get("names") or [])
    tables = data.get("tables") or []
    return functions, len(tables) if isinstance(tables, list) else 0


def contract_limit(spec_body: str) -> int:
    """Character cap for contract.yaml. It scales with the spec's interface section."""
    return max(6000, len(interface_contract(spec_body)) * 3 + 2000)


def design_gaps(spec_body: str, contract_text: str, allow_globs: list[str] | None = None) -> str:
    """Spec names the contract dropped, extras it invented, and paths that cannot be written.

    Those go back to Ava. Dev only implements a contract that stays inside the spec.
    """
    try:
        section = interface_contract(spec_body)
        declared = contract_files(section)
        loaded = yaml.safe_load(contract_text) or {}
    except yaml.YAMLError as exc:
        return f"contract.yaml is not valid YAML: {exc}"
    if not isinstance(loaded, dict):
        return "contract.yaml must be a mapping of modules and tables"
    limit = contract_limit(spec_body)
    if len(contract_text) > limit:
        return f"contract.yaml is {len(contract_text)} characters, over the {limit} cap for this spec"
    written: dict[str, set[str]] = {}
    for module in loaded.get("modules") or []:
        if isinstance(module, dict) and module.get("path"):
            written[str(module["path"])] = {str(item) for item in module.get("names") or []}
    if declared and not written:
        return "contract.yaml has no modules"
    problems: list[str] = []
    for path, names in declared.items():
        have = written.get(path, set())
        for name in names:
            if name not in have:
                problems.append(f"{path} is missing {name}")
    for path, _names in written.items():
        if "/" not in path:
            problems.append(f"{path} must be a full path such as warehouse/{path}")
        elif allow_globs is not None and not any(glob_match(path, pattern) for pattern in allow_globs):
            problems.append(f"{path} is outside the write allowlist")
        if path not in declared:
            problems.append(f"{path} is outside this spec")
    allowed_tables = declared_tables(spec_body)
    for table in loaded.get("tables") or []:
        if not isinstance(table, dict):
            continue
        name = str(table.get("name") or "")
        if name and name not in allowed_tables:
            problems.append(f"table {name} is outside this spec")
    if not problems:
        return ""
    return "contract.yaml is outside the spec:\n" + "\n".join(problems)


def paths_outside_contract(contract_text: str, written_paths: list[str]) -> str:
    """Files Dev wrote that contract.yaml does not name."""
    try:
        listed = set(_module_paths(contract_text))
    except yaml.YAMLError:
        return ""
    extra = [path for path in written_paths if path.endswith(".py") and path not in listed]
    if not extra:
        return ""
    allowed = ", ".join(sorted(listed)) or "(none)"
    return f"paths not in contract.yaml: {', '.join(extra)}. contract paths: {allowed}"


def _module_paths(contract_text: str) -> list[str]:
    loaded = yaml.safe_load(contract_text) or {}
    if not isinstance(loaded, dict):
        return []
    paths: list[str] = []
    for module in loaded.get("modules") or []:
        if isinstance(module, dict) and module.get("path"):
            paths.append(str(module["path"]))
    return paths


def feedback_route(*, design_gap: str, impl_gap: str, tests_passed: bool, ruff_ok: bool) -> str:
    """Send design holes to Ava and code or test failures to Dev."""
    if design_gap:
        return "ava"
    if impl_gap or not tests_passed or not ruff_ok:
        return "dev"
    return "none"


def render_requirements(doc: RequirementsDoc) -> str:
    sections = [
        ("Business rules", doc.business_rules),
        ("Entities", doc.entities),
        ("SCD", doc.scd),
        ("Data quality", doc.dq),
        ("SLAs", doc.slas),
        ("Acceptance", doc.acceptance),
        ("Assumptions", doc.assumptions),
        ("Open questions", doc.open_questions),
        ("Out of scope", doc.out_of_scope),
    ]
    lines = ["# Requirements", "", doc.summary, "", f"Grain: {doc.grain}", ""]
    for title, items in sections:
        lines.append(f"## {title}")
        lines.append("")
        if items:
            lines.extend(f"- {item}" for item in items)
        else:
            lines.append("- None.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_launch(doc: LaunchDoc, spec_id: str, prod_path: str) -> str:
    lines = [
        f"# Launch report: {spec_id}",
        "",
        f"Decision: **{doc.decision}**",
        "",
        doc.summary,
        "",
        "## Checklist",
        "",
    ]
    lines.extend(f"- {item}" for item in doc.checklist)
    lines.extend(
        [
            "",
            f"Prod target: `{prod_path}`",
            f"Source rows: {doc.row_count}",
            f"DQ: {'ok' if doc.dq_ok else 'not ok'}",
            f"Idempotent re-read: {'yes' if doc.idempotent else 'no'}",
            "",
        ]
    )
    return "\n".join(lines)


def riya_prompt(spec: SpecDoc, skill: Skill) -> tuple[str, str]:
    system = _system(
        "riya",
        skill,
        "Turn the spec into requirements. "
        "JSON keys: summary, business_rules, entities, grain, scd, dq, slas, acceptance, assumptions, "
        "open_questions, out_of_scope. "
        "Each key except summary and grain is a list of short strings. "
        "out_of_scope lists tables and modules this spec does not build.",
    )
    user = f"Spec id: {spec.id}\nTitle: {spec.title}\n\n{spec.body}"
    return system, user


def contract_feedback(gap: str) -> str:
    """Tess's notes and requested changes for a contract that failed the deterministic check."""
    lines = [line.strip() for line in gap.splitlines() if line.strip()]
    notes = lines[:1] or ["contract.yaml does not match the spec"]
    changes = lines[1:] or lines
    note_text = "\n".join(f"- {line}" for line in notes)
    change_text = "\n".join(f"- {line}" for line in changes)
    return f"notes:\n{note_text}\nrequested_changes:\n{change_text}"


def prior_interface_text(spec: SpecDoc) -> str:
    """Public interfaces from earlier specs. Those modules are read-only."""
    folder = Path(spec.path).parent
    chunks: list[str] = []
    for path in sorted(folder.glob("*.md")):
        if path.name >= Path(spec.path).name:
            continue
        body = path.read_text(encoding="utf-8")
        if body.startswith("---"):
            body = body.split("---", 2)[-1]
        section = interface_contract(body)
        if section:
            chunks.append(section.strip())
    return "\n\n".join(chunks)


def ava_prompt(spec: SpecDoc, skill: Skill, requirements_md: str, feedback: str = "") -> tuple[str, str]:
    """Requirements, this spec's interface, prior signatures, and the last plan notes.

    The hidden tests are not included.
    """
    interface = interface_contract(spec.body) or "(this spec has no public interface)"
    prior = prior_interface_text(spec)
    system = _system(
        "ava",
        skill,
        "Write the design around the locked interface. Keys: summary, design_md, contract_yaml, responses. "
        "Do not author signatures, constants, or table columns. The harness locks those from the spec, "
        "including the full contents of constants such as SCHEMAS. "
        "summary is one sentence. design_md is the build order and a short approach for each function. "
        "contract_yaml may list up to 15 extra helper functions per module. "
        "Do not invent tables. Tables from earlier specs, such as error_reject, may stay. "
        "Also cover the test approach, and how a re-run stays idempotent. "
        "When plan feedback is a numbered checklist, responses has one string per item, in that order. "
        "Answer every item. Do not leave a reviewer's question for the next round. "
        "Do not include test code or expected numeric results. "
        "Do not plan writes to files from earlier specs. Those files are already on disk and are read-only. "
        "Only the files this spec creates are write targets.",
    )
    prior_files, creates = module_ownership(spec.id)
    parts = [
        requirements_md.strip(),
        "",
        "## Files already in the workspace (read-only)",
        "\n".join(f"- {path}" for path in prior_files) or "- (none)",
        "",
        "## Files this spec creates",
        "\n".join(f"- {path}" for path in creates) or "- (none)",
        "",
        "## Public interface",
        interface.strip(),
    ]
    if prior:
        parts.extend(["", "## Prior public signatures", prior])
    if feedback.strip():
        parts.extend(["", "## Plan feedback", feedback.strip()])
    return system, "\n".join(parts)


def plan_review_prompt(
    role: str,
    skill: Skill,
    plan_text: str,
    requirements_md: str,
    design_md: str = "",
    responses: list[str] | None = None,
) -> tuple[str, str]:
    """Live plan review. Tess does not use this. The check for Tess is deterministic.

    The plan, the design, and the requirements are sent in full. Nothing is cut off.
    """
    system = _system(
        role,
        skill,
        "Plan review. JSON keys: verdict, items. verdict is go or changes. "
        "items is a list of specific gaps. Say go when the plan is acceptable for your role. "
        "The plan below is complete. Do not treat a list as cut off. "
        "Constant values such as SCHEMAS include every entity and column. "
        "Do not request features outside the locked interface or the spec. "
        "Schema evolution and any new public name are out of scope. "
        "Say go when the plan covers the locked interface. "
        "Do not ask for hidden tests or expected numeric results.",
    )
    parts = [
        "Requirements:",
        requirements_md.strip(),
        "",
        "Design:",
        design_md.strip() or "(none)",
        "",
        "Plan:",
        plan_text,
    ]
    if responses:
        parts.extend(["", "Ava's answers to the last review:"])
        parts.extend(f"{index}. {item}" for index, item in enumerate(responses, start=1))
    return system, "\n".join(parts)


def skill_catalog_text() -> str:
    """Short catalog Dev and Leo can pass to run_skill instead of a temp script."""
    from flowsmith.skills.registry import get_registry

    lines = [
        "Catalog skills (call run_skill with one of these; do not write a temp script for them):",
    ]
    for skill in get_registry().list():
        lines.append(f"- {skill.name}@{skill.version}: {skill.description}")
    return "\n".join(lines)


def dev_system(
    skill: Skill,
    contract: str,
    allow_globs: list[str] | None = None,
    interface: str = "",
    rules: str = "",
) -> str:
    """Stable Dev prefix. The locked interface is the first thing Dev reads.

    Retries put Tess's feedback at the end of the user message.
    The interface is the spec section, not the hidden tests.
    ``rules`` is the rest of the spec, verbatim. Dev used to get it only through Ava's design,
    and a design can drop fixed data such as a list of events.
    """
    locked = ""
    if interface.strip():
        locked = (
            "You must define exactly these names. "
            "Do not add public names that are not in this list.\n\n" + interface.strip() + "\n\n"
        )
    if rules.strip():
        locked += (
            "## The rest of the spec, verbatim\n"
            "These are the rules and the fixed data. Use the values exactly as written. "
            "Where the design differs from this text, this text wins.\n\n" + rules.strip() + "\n\n"
        )
    system = locked + _system(
        "dev",
        skill,
        "Write the warehouse modules this spec adds. "
        "JSON keys: summary, files. files is a list of {path, content}. "
        "Each path is copied from the contract, for example warehouse/staging.py. "
        "Each file object uses the keys path and content. Do not use filename, file, code, or body. "
        "Each content value is the full file, not a stub, a TODO, or the words implementation here. "
        "Implement the locked interface exactly: arguments, defaults, and return types. "
        "The harness owns that interface. Do not invent a different signature. "
        "Use the SCHEMAS columns, the CSV file names, the all_varchar setting, and the error text written there. "
        "Do not rewrite a module the interface or the user message says is already in the workspace. "
        "Keep each line within 120 characters. Ruff selects E, F, I, UP, and B. "
        "The harness runs ruff check --fix and ruff format before review. "
        "Only findings that remain after that are sent back, with file:line and the rule code. "
        "Do not write tests.",
    )
    system = system + "\n\n" + DUCKDB_CHEATSHEET
    globs = ", ".join(allow_globs or [])
    if globs:
        system += (
            "\n\nWrite allowlist: "
            + globs
            + ". A path at the workspace root, such as staging.py, is denied. "
            + "Write only the paths in the contract."
        )
    if contract.strip():
        system = system + "\n\n## Contract\n" + contract.strip()
    if interface.strip():
        system += (
            "\n\nThe pytest fixtures do not create warehouse/sqlutil.py. "
            "Write that file only when the locked interface lists it as a file this spec creates."
        )
    return system + "\n\n" + skill_catalog_text()


def format_write_denial(path: str, notes: list[str], allow_globs: list[str]) -> str:
    """Feedback Dev sees after a guardrail blocks a file."""
    allowed = ", ".join(allow_globs)
    reason = "; ".join(notes) if notes else "denied"
    lowered = reason.lower()
    if "secret" in lowered:
        return f"write denied: {path} matched the secret scan. {reason}. allowed paths: {allowed}"
    if "diff" in lowered:
        return f"write denied: {path} exceeds the diff size cap. {reason}. allowed paths: {allowed}"
    return f"write denied: {path} is outside allowlist; allowed paths: {allowed}. {reason}"


def dev_user(
    design_md: str,
    failure: str,
    existing: list[str] | None = None,
    create: list[str] | None = None,
    schema: str = "",
    current_files: str = "",
    seeded_source: str = "",
    tests: str = "",
    library: str = "",
    retry: bool = False,
) -> str:
    """Dev sees the design on the first pass, then the current files and the latest failure.

    Seeded module source and this spec's tests stay on every pass.
    """
    feedback = failure.strip() or "(none)"
    context = ""
    if seeded_source.strip():
        context += seeded_source.strip() + "\n\n"
    if tests.strip():
        context += tests.strip() + "\n\n"
    if library.strip():
        context += library.strip() + "\n\n"
    if retry:
        files = current_files.strip() or "(none yet)"
        return f"Current files:\n{files}\n\nLatest failure:\n{feedback}"
    text = f"Design:\n{design_md.strip()}\n\n"
    if schema.strip():
        text += schema.strip() + "\n\n"
    text += context
    text += f"Tess feedback:\n{feedback}"
    if existing:
        text += "\n\nAlready in the workspace. Do not rewrite: " + ", ".join(existing)
    if create:
        text += "\n\nCreate these files: " + ", ".join(create)
    return text


def tess_prompt(skill: Skill, evidence: str) -> tuple[str, str]:
    system = _system(
        "tess",
        skill,
        "Judge the build from the evidence. You do not receive test source. "
        "JSON keys: approved, route, notes, requested_changes. "
        "route is dev, ava, or none. "
        "approved is true only when route is none. "
        "notes and requested_changes are lists of strings, not objects. "
        'A change looks like "warehouse/staging.py: call check_schema". '
        "Do not request edits under tests/. The hidden tests are the oracle. "
        'Example: {"approved": false, "route": "dev", "notes": ["pytest failed"], '
        '"requested_changes": ["warehouse/staging.py: implement check_schema"]}',
    )
    return system, evidence


def dex_prompt(spec: SpecDoc, skill: Skill, passed: bool) -> tuple[str, str]:
    system = _system(
        "dex",
        skill,
        "Prepare a local deploy. Do not push and do not call GitHub. "
        "JSON keys: branch, commit_message, version, ddl, pr_summary. "
        "ddl is a SQL comment script. version is the package version.",
    )
    user = (
        f"Spec id: {spec.id}\nTitle: {spec.title}\n"
        f"Tess approved: {passed}\n"
        "Branch: flowsmith/northwind\n"
        "Version: 0.1.0\n"
        "The harness writes pr.md after the sequence and opens GitHub only when a person passes the gate."
    )
    return system, user


def leo_prompt(spec: SpecDoc, skill: Skill, evidence: str) -> tuple[str, str]:
    system = _system(
        "leo",
        skill,
        "Decide go or no-go for this spec. "
        "JSON keys: decision, summary, checklist, row_count, dq_ok, idempotent. "
        "decision is go or no-go. checklist is a list of short strings. "
        "For a staging spec, call run_skill staging_ingest and dq_rules instead of a temp script.",
    )
    return system + "\n\n" + skill_catalog_text(), f"Spec id: {spec.id}\n\n{evidence}"


def tess_action(
    route: str,
    *,
    impl_gap: str,
    tests_passed: bool,
    write_denied: bool = False,
    ruff_note: str = "",
    contract_note: str = "",
) -> str:
    if route == "none":
        return "review approved, tests passed"
    if route == "ava":
        return "sent back to Ava, contract does not match the spec"
    if write_denied:
        return "sent back to Dev, write denied"
    if impl_gap:
        if contract_note:
            return f"sent back to Dev, {contract_note}"
        return "sent back to Dev, contract check failed"
    if not tests_passed:
        return "sent back to Dev, pytest failed"
    if ruff_note:
        return f"sent back to Dev, {ruff_note}"
    return "sent back to Dev, ruff failed"


def empty_requirements() -> RequirementsDoc:
    return RequirementsDoc(summary="")


def empty_design() -> DesignDoc:
    return DesignDoc(summary="", design_md="", contract_yaml="")


def empty_verdict() -> TessVerdict:
    return TessVerdict(approved=False, route="dev")


def empty_deploy() -> DeployDoc:
    return DeployDoc(branch="", commit_message="", version="", ddl="", pr_summary="")


def empty_launch() -> LaunchDoc:
    return LaunchDoc(decision="no-go", summary="")
