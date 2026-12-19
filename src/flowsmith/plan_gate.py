"""Plan review and the contract findings Tess sends back.

The check compares a contract to the spec's public interface. It does not read
hidden tests. Signature comparison uses parameter names and defaults. Annotation
text is normalized, and a more specific actual annotation may satisfy a shorter
expected one.
"""

from __future__ import annotations

import importlib
import inspect
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from flowsmith.catalog import SCENARIOS
from flowsmith.live import (
    _bullet_name,
    _is_table_name,
    contract_files,
    declared_tables,
    interface_contract,
    interface_tables,
)
from flowsmith.models import ExecutionPlan, PlanModule, PlanTable, SpecDoc
from flowsmith.roles import PERSONAS, design_gaps

_SIG = re.compile(r"`([A-Za-z_][\w.]*)\(([^)]*)\)(?:\s*->\s*([^`]+))?`")
_CONSTANT_VALUE = re.compile(r"the constant\s+`([^`]*)`")
_COLUMN_LIST = "Columns, in order, are the headers of those files:"
_GAP_WORDS = ("cut off", "cuts off", "truncat", "omit", "incomplete", "not include", "not shown", "leaves out")
_QUESTION_WORDS = ("how ", "why ", "explain", "describe", "verify", "re-read", "reread")
_BARE_NAME = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
_METHODISH = re.compile(
    r"^(?:upsert|record|publish|read|save|connect|consume|stage|build|apply|validate|"
    r"load|write|open|reset|ensure|register|handle|process|close|park|quarantine)(?:_|$)"
)
_MISSING_NAME = re.compile(r"^(\S+) is missing (\S+)$")
_MAX_HELPERS = 15


@dataclass(frozen=True)
class ParsedSig:
    name: str
    params: str
    returns: str

    def text(self) -> str:
        if self.returns:
            return f"({self.params}) -> {self.returns}"
        return f"({self.params})"


@dataclass(frozen=True)
class Param:
    name: str
    annotation: str | None
    default: str | None
    kind: str


def locked_interface_text(spec: SpecDoc) -> str:
    """Public interface the harness owns. Ava does not retype these signatures."""
    from flowsmith.live import module_ownership

    prior, creates = module_ownership(spec.id)
    own = interface_contract(spec.body).strip() or "(this spec has no public interface)"
    prior_lines = "\n".join(f"- {path}" for path in prior) or "- (none)"
    create_lines = "\n".join(f"- {path}" for path in creates) or "- (none)"
    parts = [
        "## Locked interface",
        "These signatures, constants, tables, and columns are fixed from the spec.",
        "Do not retype them. The harness writes them into the plan.",
        "",
        "## Files already in the workspace (read-only)",
        "Do not rewrite these. They are the reference modules from earlier specs.",
        prior_lines,
        "",
        "## Files this spec creates",
        "Dev must create these files. They are not already in the workspace.",
        create_lines,
        "",
        own,
    ]
    constants = constant_values(interface_contract(spec.body))
    if constants:
        rendered = yaml.safe_dump(constants, sort_keys=False).strip()
        parts.extend(
            [
                "",
                "## Locked constant values",
                "These values are complete. Do not shorten a list or drop an entry.",
                "",
                rendered,
            ]
        )
    dependencies = _dependency_interface_text(spec.id)
    if dependencies:
        parts.extend(
            [
                "",
                "## Dependencies (read-only)",
                "Earlier specs already provide these modules. Do not rewrite them.",
                "stage_all keeps (con, data_dir).",
                "",
                dependencies,
            ]
        )
    return "\n".join(parts).strip() + "\n"


def autofix_contract(spec_body: str, contract_text: str, spec_id: str) -> tuple[str, int, int]:
    """Overwrite wrong required signatures and add anything the spec still requires.

    Extra helper functions stay, up to 15 per module. Tables that are neither
    in this spec nor in an earlier spec are removed. Returns the YAML plus how
    many signatures and tables were repaired. This does not call a model.
    """
    try:
        data = yaml.safe_load(contract_text) or {}
    except yaml.YAMLError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    modules = data.get("modules")
    if not isinstance(modules, list):
        modules = []
    tables = data.get("tables")
    if not isinstance(tables, list):
        tables = []
    section = interface_contract(spec_body)
    locked = _locked_entries(section)
    signature_fixes = 0
    kept_modules: list[dict] = []
    by_path: dict[str, dict] = {}
    for module in modules:
        if not isinstance(module, dict) or not module.get("path"):
            continue
        path = str(module["path"])
        if path not in locked:
            signature_fixes += len(_as_str_list(module.get("names")))
            continue
        module["names"] = _as_str_list(module.get("names"))
        module["signatures"] = _as_str_list(module.get("signatures"))
        kept_modules.append(module)
        by_path[path] = module
    modules = kept_modules
    for path, entries in locked.items():
        module = by_path.get(path)
        if module is None:
            module = {"path": path, "names": [], "signatures": []}
            modules.append(module)
            by_path[path] = module
        names: list[str] = module["names"]
        signatures: list[str] = module["signatures"]
        index = _signature_index(signatures)
        locked_names = {name for name, _, _ in entries}
        for name, bullet, parsed in entries:
            changed = False
            if name not in names:
                names.append(name)
                changed = True
            if parsed is None:
                if changed:
                    signature_fixes += 1
                continue
            replacement = bullet or f"`{name}{parsed.text()}`"
            slot = index.get(name)
            if slot is None:
                signatures.append(replacement)
                index[name] = len(signatures) - 1
                changed = True
            else:
                match = next((item for item in _parse_sigs(signatures[slot]) if item.name == name), None)
                if match is None or not _compatible(parsed, match.text()):
                    signatures.append(replacement)
                    index[name] = len(signatures) - 1
                    changed = True
            if changed:
                signature_fixes += 1
        extras = [name for name in names if name not in locked_names]
        if len(extras) > _MAX_HELPERS:
            drop = set(extras[_MAX_HELPERS:])
            module["names"] = [name for name in names if name not in drop]
            module["signatures"] = [line for line in signatures if not _line_only_names(line, drop)]
            signature_fixes += len(drop)
    table_fixes = 0
    allowed_tables = _allowed_tables(spec_id, spec_body)
    kept_tables: list[dict] = []
    by_name: dict[str, dict] = {}
    for table in tables:
        if not isinstance(table, dict) or not table.get("name"):
            continue
        name = str(table["name"])
        if name not in allowed_tables:
            table_fixes += 1
            continue
        table["columns"] = _as_str_list(table.get("columns"))
        kept_tables.append(table)
        by_name[name] = table
    tables = kept_tables
    for name, columns in interface_tables(section):
        table = by_name.get(name)
        if table is None:
            tables.append({"name": name, "columns": list(columns)})
            table_fixes += 1
            continue
        have = table["columns"]
        missing = [column for column in columns if column not in have]
        if missing:
            table["columns"] = have + missing
            table_fixes += 1
    data["modules"] = modules
    data["tables"] = tables
    constants = constant_values(section)
    if constants:
        current = data.get("constants")
        if current not in (None, {}) and current != constants:
            signature_fixes += 1
        data["constants"] = constants
    data.setdefault("layers", [])
    data.setdefault("restart", "Re-runs upsert by business key or resume from the last successful step.")
    data.setdefault("quarantine", "Rows that fail a blocking rule land in error_reject and are not loaded.")
    return yaml.safe_dump(data, sort_keys=False), signature_fixes, table_fixes


def constant_values(section: str) -> dict[str, dict[str, object]]:
    """Full values of required constants, keyed by module path.

    ``SCHEMAS`` keeps every extract and its columns in spec order. A scalar
    such as ``WATERMARK_OP`` keeps the quoted constant.
    """
    current: str | None = None
    found: dict[str, dict[str, object]] = {}
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            continue
        if current is None or not line.startswith("- `"):
            continue
        name = _bullet_name(line)
        if name is None or not name.isupper():
            continue
        mapping = _mapping_constant(line)
        if mapping is not None:
            found.setdefault(current, {})[name] = mapping
            continue
        match = _CONSTANT_VALUE.search(line)
        if match:
            value = match.group(1)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                value = value[1:-1]
            found.setdefault(current, {})[name] = value
    return found


def _mapping_constant(line: str) -> dict[str, list[str]] | None:
    if _COLUMN_LIST not in line:
        return None
    tail = line.split(_COLUMN_LIST, 1)[1].strip().rstrip(".")
    found: dict[str, list[str]] = {}
    for part in re.split(r"\.\s+(?=[a-z0-9_]+:)", tail):
        if ":" not in part:
            continue
        name, cols = part.split(":", 1)
        columns = [piece.strip().rstrip(".") for piece in cols.split(",") if piece.strip()]
        key = name.strip()
        if key and columns:
            found[key] = columns
    return found or None


def review_checklist(signoffs: list[object]) -> str:
    """Numbered list Ava answers, one ``responses`` entry per item."""
    lines = [
        "Answer every numbered item in the responses field, one string per item, in this order.",
        "Do not skip an item. Say how the plan covers it, or the change you made.",
    ]
    number = 1
    for signoff in signoffs:
        verdict = getattr(signoff, "verdict", "")
        role = str(getattr(signoff, "role", ""))
        items = list(getattr(signoff, "items", []) or [])
        if verdict != "changes":
            continue
        who = PERSONAS.get(role, (role.title(), ""))[0]
        for piece in items:
            lines.append(f"{number}. [{who}] {piece}")
            number += 1
    if number == 1:
        return ""
    return "\n".join(lines)


def item_out_of_scope(item: str, spec_body: str, interface: str) -> bool:
    """True when a reviewer asks for a feature the spec does not name.

    Schema evolution and new public names are notes. They do not send the plan back.
    """
    lowered = item.lower()
    if "schema evolution" in lowered or "handle_schema_evolution" in lowered:
        return True
    names = re.findall(r"`([A-Za-z_][\w.]*)`", item)
    names.extend(re.findall(r"\b([a-z]+(?:_[a-z0-9]+)+)\b", item))
    blob = f"{spec_body}\n{interface}"
    unknown = [name for name in names if name not in blob]
    return bool(unknown)


_CITED_PATH = re.compile(r"\b[\w-]+(?:/[\w.-]+)*\.(?:py|ya?ml|sql|json|csv)\b")
_CITED_SNAKE = re.compile(r"(?<![\w])_?[a-z]+(?:_[a-z0-9]+)+\b")
_CITED_CONSTANT = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")


def cited_names(item: str) -> list[str]:
    """Identifiers, constants, and file paths a reviewer item names."""
    names = re.findall(r"`([^`]+)`", item)
    names += _CITED_PATH.findall(item)
    names += _CITED_SNAKE.findall(item)
    names += _CITED_CONSTANT.findall(item)
    return [name.strip() for name in names if name.strip()]


def item_grounded(item: str, spec_body: str, interface: str) -> bool:
    """True when a reviewer item names something the spec or the locked interface contains.

    An item that cites nothing from either is a style note. It is kept as advice and does not block.
    """
    blob = f"{spec_body}\n{interface}"
    return any(name in blob for name in cited_names(item))


def item_covered_by_lock(item: str, spec_body: str, interface: str) -> bool:
    """True when a reviewer flagged text the locked interface or the spec already contains."""
    lowered = item.lower()
    if any(word in lowered for word in _QUESTION_WORDS) and not any(word in lowered for word in _GAP_WORDS):
        return False
    if not any(word in lowered for word in _GAP_WORDS):
        return False
    names = re.findall(r"`([^`]+)`", item) + re.findall(r"\b([A-Z][A-Z0-9_]{2,})\b", item)
    if not names:
        return False
    blob = f"{interface}\n{spec_body}"
    return all(name in blob for name in names)


def plan_feedback(findings: list[str]) -> str:
    """Text Ava sees. Signature lines keep expected vs actual, not only the name."""
    if not findings:
        return ""
    return (
        "These findings were not autofixed. "
        "A signature line shows expected vs actual. Do not retype a locked signature.\n" + "\n".join(findings)
    )


def plan_findings(
    spec_body: str,
    contract_text: str,
    allow_globs: list[str] | None = None,
    spec_id: str = "",
) -> list[str]:
    """Actionable gaps between the spec interface and Ava's contract."""
    findings: list[str] = []
    gap = design_gaps(spec_body, contract_text, allow_globs)
    for raw in gap.splitlines():
        line = raw.strip()
        if not line or line.startswith("contract.yaml is outside"):
            continue
        match = _MISSING_NAME.match(line)
        if match:
            module = match.group(1).removesuffix(".py").replace("/", ".")
            findings.append(f"missing fn {module}.{match.group(2)}")
            continue
        if line.startswith("table ") and "outside this spec" in line:
            name = line.split()[1]
            if name in _prior_tables(spec_id):
                continue
            findings.append(f"invented table {name}")
            continue
        findings.append(line)
    findings.extend(_signature_findings(spec_body, contract_text))
    findings.extend(_table_findings(spec_body, contract_text, spec_id))
    return _unique(findings)


def code_findings(workspace: Path, spec_body: str, contract_text: str, spec_id: str) -> list[str]:
    """Compare written modules to the plan's signatures. Cites expected vs actual."""
    expected = _signatures_by_path(interface_contract(spec_body))
    for path, sigs in _dependency_signatures(spec_id).items():
        expected.setdefault(path, []).extend(sigs)
    problems: list[str] = []
    from flowsmith.live import warehouse_import_lock

    with warehouse_import_lock:
        problems.extend(_code_findings_locked(workspace, spec_body, contract_text, spec_id, expected))
    return _unique(problems)


def _code_findings_locked(
    workspace: Path,
    spec_body: str,
    contract_text: str,
    spec_id: str,
    expected: dict[str, list[ParsedSig]],
) -> list[str]:
    problems: list[str] = []
    inserted = False
    if str(workspace) not in sys.path:
        sys.path.insert(0, str(workspace))
        inserted = True
    removed = {
        key: sys.modules.pop(key) for key in list(sys.modules) if key == "warehouse" or key.startswith("warehouse.")
    }
    try:
        for path, sigs in expected.items():
            module_name = path.removesuffix(".py").replace("/", ".")
            file = workspace / path
            if not file.is_file():
                if path in _owned_paths(spec_id):
                    for sig in sigs:
                        problems.append(f"missing fn {module_name}.{sig.name}")
                continue
            try:
                module = importlib.import_module(module_name)
            except Exception as exc:
                leaf = sigs[0].name if sigs else module_name
                problems.append(f"missing fn {module_name}.{leaf}")
                problems.append(
                    f"ImportError: cannot import name {leaf!r} from {module_name!r} ({type(exc).__name__}: {exc})"
                )
                continue
            for sig in sigs:
                obj = _resolve(module, sig.name)
                if obj is None:
                    problems.append(f"missing fn {module_name}.{sig.name}")
                    continue
                try:
                    actual = _callable_text(obj)
                except (TypeError, ValueError):
                    continue
                if not _compatible(sig, actual):
                    problems.append(f"sig mismatch {sig.name}: expected {sig.text()}; actual {actual}")
            for name, required in constant_values(interface_contract(spec_body)).get(path, {}).items():
                actual = getattr(module, name, None)
                if actual != required:
                    problems.append(f"constant {name}: expected {required!r}; actual {actual!r}")
        problems.extend(_missing_tables_in_source(workspace, spec_id, contract_text))
    finally:
        for key in list(sys.modules):
            if key == "warehouse" or key.startswith("warehouse."):
                sys.modules.pop(key, None)
        sys.modules.update(removed)
        if inserted and str(workspace) in sys.path:
            sys.path.remove(str(workspace))
    return _unique(problems)


def interface_rejection(workspace: Path, spec: SpecDoc, contract_text: str) -> tuple[str, list[str]]:
    """Missing locked names, with the full interface. Empty when the code matches."""
    items = code_findings(workspace, spec.body, contract_text, spec.id)
    if not items:
        return "", []
    text = (
        "Locked interface check failed. You must define exactly these names.\n"
        + locked_interface_text(spec)
        + "\n\nMissing or mismatched:\n"
        + "\n".join(items)
    )
    return text, items


def materialize_plan(spec: SpecDoc, contract_text: str) -> ExecutionPlan:
    """Build the plan from the contract plus prior-spec signatures."""
    modules = _modules_from_yaml(contract_text)
    tables = _tables_from_yaml(contract_text)
    dependencies = [
        PlanModule(path=path, names=[sig.name for sig in sigs], signatures=[sig.text() for sig in sigs])
        for path, sigs in _dependency_signatures(spec.id).items()
    ]
    return ExecutionPlan(
        modules=modules,
        dependencies=dependencies,
        tables=tables,
        build_order=[item.path for item in modules],
        test_approach=(
            "Import the public names in this plan. Cover the behaviors stated in the spec. "
            "Do not copy hidden tests or expected numeric results."
        ),
        deploy={"branch": "flowsmith/northwind", "version": "0.1.0", "ddl": "local SQL note"},
        launch="Idempotent re-run of the batch. No network. Go only after Tess approves.",
        interface=locked_interface_text(spec),
        constants=constant_values(interface_contract(spec.body)),
    )


def reviewer_items(
    role: str,
    *,
    requirements_md: str,
    plan: ExecutionPlan,
    allow_globs: list[str],
    spec_id: str,
) -> list[str]:
    """Deterministic sign-off for one reviewer. Empty means go."""
    if role == "riya":
        if not requirements_md.strip():
            return ["requirements are empty"]
        return []
    if role == "dev":
        from flowsmith.guardrails import glob_match

        deps = {item.path for item in plan.dependencies}
        items: list[str] = []
        for module in plan.modules:
            if module.path in deps:
                items.append(f"dependency {module.path} is not a write target")
            elif allow_globs and not any(glob_match(module.path, pattern) for pattern in allow_globs):
                items.append(f"{module.path} is outside the write allowlist")
        return _unique(items)
    if role == "dex":
        if not plan.deploy.get("branch") or not plan.deploy.get("version"):
            return ["deploy branch and version are missing"]
        return []
    if role == "leo":
        text = plan.launch.lower()
        items = []
        if "re-run" not in text and "idempotent" not in text:
            items.append("launch does not say the batch can re-run")
        if "no network" not in text and "network" not in text:
            items.append("launch does not say the run stays off the network")
        return items
    return []


def short_findings(items: list[str]) -> str:
    """Log fragment such as ``missing fn build_snapshots, sig mismatch stage_all``."""
    parts: list[str] = []
    for item in items:
        broken = re.search(r"\((SyntaxError|IndentationError): (.+?)\)$", item)
        if broken and not item.startswith(("missing fn ", "sig mismatch ")):
            # The module does not import, so every name in it looks missing. Say why.
            label = f"{broken.group(1)}: {broken.group(2)}"
            if label not in parts:
                parts.insert(0, label)
            continue
        if item.startswith("sig mismatch "):
            name = item.split()[2].split(":")[0].split(".")[-1]
            label = f"sig mismatch {name}"
        elif item.startswith("missing fn "):
            label = f"missing fn {item.split()[-1].split('.')[-1]}"
        elif item.startswith("missing table "):
            label = item
        elif item.startswith("invented table "):
            label = item
        elif item.startswith("constant "):
            label = item.split(":", 1)[0]
        else:
            continue
        if label not in parts:
            parts.append(label)
    return ", ".join(parts[:6])


def contract_summary(items: list[str]) -> str:
    short = short_findings(items)
    if not short:
        return "contract failed"
    return f"contract failed: {short}"


_SEEDED_HINT = (
    "the error is raised in seeded code; the bug is in how YOUR code calls it "
    "or the tables YOUR code creates. Do not edit seeded files."
)


def seeded_call_hint(output: str, seeded: set[str], owned: set[str]) -> str:
    """When a traceback dies inside a read-only module, point at Dev's caller."""
    frames = _traceback_frames(output)
    caller: tuple[str, str] | None = None
    seeded_frame: tuple[str, str] | None = None
    for path, line in frames:
        owned_name = _matching_relative(path, owned)
        seeded_name = _matching_relative(path, seeded)
        if owned_name:
            caller = (owned_name, line)
        if seeded_name:
            seeded_frame = (seeded_name, line)
    if seeded_frame is None:
        return ""
    hint = _SEEDED_HINT
    if caller:
        hint += f" Calling frame: {caller[0]}:{caller[1]}."
    hint += f" Seeded frame: {seeded_frame[0]}:{seeded_frame[1]}."
    return hint


def failure_signature(text: str) -> str:
    """Stable identity of a failure, ignoring Dev's own line numbers."""
    if not text.strip():
        return ""
    failed = re.findall(r"^FAILED\s+(\S+)", text, re.M)
    errors = [re.sub(r"\s+", " ", item).strip() for item in re.findall(r"^E\s+(.+)$", text, re.M)]
    if failed or errors:
        return "pytest\n" + "\n".join(failed[:5] + errors[:5])
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(_SEEDED_HINT):
            continue
        if stripped.startswith("Your previous fix did not change"):
            continue
        if stripped.startswith(("Calling frame:", "Seeded frame:", "### ", "Pytest:", "…")):
            continue
        lines.append(stripped)
    if not lines:
        return ""
    return "note\n" + "\n".join(lines[:8])


def _traceback_frames(output: str) -> list[tuple[str, str]]:
    frames: list[tuple[str, str]] = []
    for match in re.finditer(r'File "([^"]+\.py)", line (\d+)', output):
        frames.append((match.group(1), match.group(2)))
    for match in re.finditer(r"^(\S+\.py):(\d+):", output, re.M):
        frames.append((match.group(1), match.group(2)))
    return frames


def _matching_relative(path: str, names: set[str]) -> str | None:
    normalized = path.replace("\\", "/")
    for name in names:
        if normalized == name or normalized.endswith("/" + name):
            return name
    return None


_SECTION_HEADER = re.compile(r"^_{3,} (.+?) _{3,}$")
_FRAME_LOCATION = re.compile(r"^\S+\.py:\d+:")
_RESULT_COUNTS = re.compile(r"\b\d+ (?:failed|passed|errors?|skipped)\b")


def _failure_sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Each pytest failure block, reduced to frame locations, ``>`` lines, and ``E`` lines."""
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for raw in lines:
        line = raw.rstrip()
        header = _SECTION_HEADER.match(line.strip())
        if header and header.group(1).strip("_ "):
            current = []
            sections.append((header.group(1).strip(), current))
            continue
        if line.startswith("====="):
            current = None
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith(">") or _FRAME_LOCATION.match(stripped):
            current.append(stripped)
        elif line.startswith("E ") and stripped != "E":
            current.append(line)
    return sections


def pytest_feedback(output: str, limit: int = 4000) -> str:
    """Failure summary built from pytest output alone. No model call.

    Failing test ids and the result counts come first, then one short traceback
    per failure: frame locations, the failing source line, and up to 8 ``E``
    lines. Capped at about ``limit`` characters. Output with no failure blocks
    keeps its tail, so a crash or collection error still shows its last lines.
    """
    text = output.strip()
    if not text:
        return ""
    lines = text.splitlines()
    sections = [(name, body) for name, body in _failure_sections(lines) if body]
    if not sections:
        if len(text) <= limit:
            return text
        return "…(trimmed)\n" + text[-limit:]
    ids = [line.strip() for line in lines if line.startswith(("FAILED ", "ERROR "))]
    counts = [line.strip(" =") for line in lines if _RESULT_COUNTS.search(line) and " in " in line]
    head = ids[:20]
    if len(ids) > 20:
        head.append(f"… {len(ids) - 20} more")
    if counts:
        head.append(counts[-1])
    out = "\n".join(head)
    for name, body in sections:
        errors = [item for item in body if item.startswith("E ")][:8]
        frames = [item for item in body if not item.startswith("E ")][-6:]
        block = f"\n\n### {name}\n" + "\n".join(frames + errors)
        if len(out) + len(block) > limit:
            out += f"\n\n…({len(sections)} failure blocks; the rest were trimmed)"
            break
        out += block
    return out.strip()[: limit + 80]


def stop_signature(text: str) -> str:
    """Failing test ids plus the first assertion line. Used to stop a repeating Dev loop."""
    if not text.strip():
        return ""
    ids = sorted({match.split(" - ", 1)[0].strip() for match in re.findall(r"^(?:FAILED|ERROR)\s+(.+)$", text, re.M)})
    first_error = next((re.sub(r"\s+", " ", item).strip() for item in re.findall(r"^E\s+(.+)$", text, re.M)), "")
    if ids or first_error:
        return "pytest\n" + "\n".join(ids) + "\n" + first_error
    return failure_signature(text)


def dev_retry_detail(
    *,
    denial_text: str,
    impl_gap: str,
    gap: str,
    tests_passed: bool,
    pytest_text: str,
    ruff_ok: bool,
    ruff_text: str,
) -> str:
    """Text Dev sees on the next attempt. Pytest keeps the node id and the E line."""
    if not ruff_ok and tests_passed and ruff_text and not impl_gap and not gap and not denial_text:
        return ruff_text
    parts: list[str] = []
    if denial_text:
        parts.append(denial_text)
    if impl_gap:
        parts.append(impl_gap)
    if gap:
        parts.append(gap)
    if not tests_passed and pytest_text:
        parts.append(pytest_feedback(pytest_text))
    if not ruff_ok and ruff_text:
        parts.append(ruff_text)
    return "\n".join(part for part in parts if part)


def _signature_findings(spec_body: str, contract_text: str) -> list[str]:
    expected = _signatures_by_path(interface_contract(spec_body))
    actual = _signatures_by_path_yaml(contract_text)
    findings: list[str] = []
    for path, sigs in expected.items():
        have = {item.name: item for item in actual.get(path, [])}
        for sig in sigs:
            other = have.get(sig.name)
            if other is None:
                findings.append(f"sig mismatch {sig.name}: expected {sig.text()}; actual (missing)")
                continue
            if not _compatible(sig, other.text()):
                findings.append(f"sig mismatch {sig.name}: expected {sig.text()}; actual {other.text()}")
    return findings


def _table_findings(spec_body: str, contract_text: str, spec_id: str = "") -> list[str]:
    expected = interface_tables(interface_contract(spec_body))
    actual = {table.name: table.columns for table in _tables_from_yaml(contract_text)}
    findings: list[str] = []
    for name, columns in expected:
        if name not in actual:
            findings.append(f"missing table {name}")
            continue
        for column in columns:
            if column not in actual[name]:
                findings.append(f"missing table {name} column {column}")
    allowed = _allowed_tables(spec_id, spec_body)
    for name in actual:
        if name and name not in allowed:
            findings.append(f"invented table {name}")
    return findings


def _locked_entries(section: str) -> dict[str, list[tuple[str, str | None, ParsedSig | None]]]:
    """Required name, original bullet, and parsed signature for each spec module.

    A bullet can lock a class, its constructor, ``Class.method`` calls, and
    public methods named on that class line.
    """
    bullets = _signature_bullets(section)
    parsed = {path: {sig.name: sig for sig in sigs} for path, sigs in _signatures_by_path(section).items()}
    found: dict[str, list[tuple[str, str | None, ParsedSig | None]]] = {}
    for path, names in contract_files(section).items():
        rows: list[tuple[str, str | None, ParsedSig | None]] = []
        seen: set[str] = set()
        for name in names:
            rows.append((name, bullets.get(path, {}).get(name), parsed.get(path, {}).get(name)))
            seen.add(name)
        for name, sig in parsed.get(path, {}).items():
            if name in seen:
                continue
            rows.append((name, bullets.get(path, {}).get(name), sig))
            seen.add(name)
        for name in _bare_methods(section, path):
            if name in seen:
                continue
            rows.append((name, None, None))
            seen.add(name)
        found[path] = rows
    return found


def _signature_bullets(section: str) -> dict[str, dict[str, str]]:
    current: str | None = None
    found: dict[str, dict[str, str]] = {}
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            found.setdefault(current, {})
            continue
        if current is None or not line.startswith("- `"):
            continue
        bullet = _bullet_name(line)
        for sig in _kept_sigs(line):
            if sig.name in found[current]:
                continue
            if sig.name == bullet:
                found[current][sig.name] = line[2:].strip()
            else:
                found[current][sig.name] = f"`{sig.name}{sig.text()}`"
    return found


def _signature_index(signatures: list[str]) -> dict[str, int]:
    index: dict[str, int] = {}
    for slot, line in enumerate(signatures):
        for sig in _parse_sigs(line):
            index.setdefault(sig.name, slot)
    return index


def _line_only_names(line: str, drop: set[str]) -> bool:
    parsed = _parse_sigs(line)
    return bool(parsed) and all(sig.name in drop for sig in parsed)


def _allowed_tables(spec_id: str, spec_body: str) -> set[str]:
    return set(declared_tables(spec_body)) | _prior_tables(spec_id)


def _prior_tables(spec_id: str) -> set[str]:
    if spec_id not in SCENARIOS:
        return set()
    names: set[str] = set()
    order = list(SCENARIOS)
    root = _specs_dir()
    for earlier in order[: order.index(spec_id)]:
        path = _spec_file(root, earlier)
        if path is None:
            continue
        body = path.read_text(encoding="utf-8")
        if body.startswith("---"):
            body = body.split("---", 2)[-1]
        names |= declared_tables(body)
    return names


def _as_str_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [part.strip() for part in value.splitlines() if part.strip()]
        return parts or ([value] if value.strip() else [])
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _dependency_interface_text(spec_id: str) -> str:
    if spec_id not in SCENARIOS:
        return ""
    order = list(SCENARIOS)
    chunks: list[str] = []
    root = _specs_dir()
    for earlier in order[: order.index(spec_id)]:
        path = _spec_file(root, earlier)
        if path is None:
            continue
        body = path.read_text(encoding="utf-8")
        if body.startswith("---"):
            body = body.split("---", 2)[-1]
        section = interface_contract(body)
        if section:
            chunks.append(section.strip())
    return "\n\n".join(chunks)


def _bare_methods(section: str, path: str) -> list[str]:
    """Public methods named on a class bullet without their own signature."""
    current: str | None = None
    found: list[str] = []
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            continue
        if current != path or not line.startswith("- `"):
            continue
        bullet = _bullet_name(line)
        if bullet is None or not bullet[:1].isupper() or bullet.isupper():
            continue
        for match in _BARE_NAME.finditer(line):
            name = match.group(1)
            if name == bullet or _is_table_name(name, line) or not _METHODISH.match(name):
                continue
            if name.endswith(("_key", "_id", "_at", "_code", "_name", "_amount", "_date")):
                continue
            qualified = f"{bullet}.{name}"
            if qualified not in found:
                found.append(qualified)
    return found


def _kept_sigs(line: str) -> list[ParsedSig]:
    """Constructor, function, and Class.method signatures. Not prose calls."""
    if not line.startswith("- `"):
        return []
    bullet = _bullet_name(line)
    if bullet is None:
        return []
    kept: list[ParsedSig] = []
    for sig in _parse_sigs(line):
        if sig.name == bullet or sig.name.startswith(f"{bullet}."):
            kept.append(sig)
    return kept


def _signatures_by_path(section: str) -> dict[str, list[ParsedSig]]:
    current: str | None = None
    found: dict[str, list[ParsedSig]] = {}
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            found.setdefault(current, [])
            continue
        if current is None:
            continue
        found[current].extend(_kept_sigs(line))
    return found


def _signatures_by_path_yaml(contract_text: str) -> dict[str, list[ParsedSig]]:
    found: dict[str, list[ParsedSig]] = {}
    for module in _modules_from_yaml(contract_text):
        sigs: list[ParsedSig] = []
        for line in module.signatures:
            sigs.extend(_parse_sigs(line))
        found[module.path] = sigs
    return found


def _parse_sigs(text: str) -> list[ParsedSig]:
    sigs: list[ParsedSig] = []
    for match in _SIG.finditer(text):
        sigs.append(ParsedSig(match.group(1), _norm_space(match.group(2)), _norm_space(match.group(3) or "")))
    return sigs


def _modules_from_yaml(contract_text: str) -> list[PlanModule]:
    try:
        data = yaml.safe_load(contract_text) or {}
    except yaml.YAMLError:
        return []
    if not isinstance(data, dict):
        return []
    modules: list[PlanModule] = []
    for module in data.get("modules") or []:
        if not isinstance(module, dict) or not module.get("path"):
            continue
        modules.append(
            PlanModule(
                path=str(module["path"]),
                names=[str(item) for item in module.get("names") or []],
                signatures=[str(item) for item in module.get("signatures") or []],
            )
        )
    return modules


def _tables_from_yaml(contract_text: str) -> list[PlanTable]:
    try:
        data = yaml.safe_load(contract_text) or {}
    except yaml.YAMLError:
        return []
    if not isinstance(data, dict):
        return []
    tables: list[PlanTable] = []
    for table in data.get("tables") or []:
        if not isinstance(table, dict) or not table.get("name"):
            continue
        tables.append(PlanTable(name=str(table["name"]), columns=[str(item) for item in table.get("columns") or []]))
    return tables


def _dependency_signatures(spec_id: str) -> dict[str, list[ParsedSig]]:
    if spec_id not in SCENARIOS:
        return {}
    order = list(SCENARIOS)
    found: dict[str, list[ParsedSig]] = {}
    root = _specs_dir()
    for earlier in order[: order.index(spec_id)]:
        path = _spec_file(root, earlier)
        if path is None:
            continue
        body = path.read_text(encoding="utf-8")
        if body.startswith("---"):
            body = body.split("---", 2)[-1]
        for module, sigs in _signatures_by_path(interface_contract(body)).items():
            found.setdefault(module, []).extend(sigs)
    return found


def _specs_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "specs"


def _spec_file(root: Path, spec_id: str) -> Path | None:
    matches = sorted(root.glob(f"*_{spec_id}.md"))
    if matches:
        return matches[0]
    matches = sorted(root.glob("*.md"))
    for path in matches:
        if spec_id in path.name:
            return path
    return None


def _owned_paths(spec_id: str) -> list[str]:
    scenario = SCENARIOS.get(spec_id)
    if scenario is None:
        return []
    return [path for path in scenario.files if path.endswith(".py")]


def _missing_tables_in_source(workspace: Path, spec_id: str, contract_text: str) -> list[str]:
    owned = _owned_paths(spec_id)
    if not owned:
        return []
    source = "\n".join((workspace / path).read_text(encoding="utf-8") for path in owned if (workspace / path).is_file())
    findings: list[str] = []
    for table in _tables_from_yaml(contract_text):
        if table.name and table.name not in source:
            findings.append(f"missing table {table.name}")
    return findings


def _resolve(module: object, name: str) -> object | None:
    current: object | None = module
    for part in name.split("."):
        if current is None or not hasattr(current, part):
            return None
        current = getattr(current, part)
    return current


def _callable_text(obj: object) -> str:
    sig = inspect.signature(obj)
    parts: list[str] = []
    keyword_only = False
    for name, param in sig.parameters.items():
        if name == "self":
            continue
        if param.kind is inspect.Parameter.KEYWORD_ONLY and not keyword_only:
            parts.append("*")
            keyword_only = True
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            parts.append(f"*{name}")
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            parts.append(f"**{name}")
            continue
        piece = name
        if param.annotation is not inspect.Parameter.empty:
            piece += f": {_ann_of(param.annotation)}"
        if param.default is not inspect.Parameter.empty:
            piece += f" = {_default_of(param.default)}"
        parts.append(piece)
    rendered = ", ".join(parts)
    if sig.return_annotation is inspect.Signature.empty:
        return f"({rendered})"
    return f"({rendered}) -> {_ann_of(sig.return_annotation)}"


def _compatible(expected: ParsedSig, actual_text: str) -> bool:
    actual = _parse_rendered(actual_text)
    if actual is None:
        return False
    exp_params = _parse_params(expected.params)
    act_params = _parse_params(actual.params)
    if [item.name for item in exp_params] != [item.name for item in act_params]:
        return False
    if [item.kind for item in exp_params] != [item.kind for item in act_params]:
        return False
    for left, right in zip(exp_params, act_params, strict=True):
        if left.default != right.default:
            return False
        if left.annotation and right.annotation and not _ann_match(left.annotation, right.annotation):
            return False
    if expected.returns and actual.returns and not _ann_match(expected.returns, actual.returns):
        return False
    return True


def _parse_rendered(text: str) -> ParsedSig | None:
    body = text.strip()
    returns = ""
    if " -> " in body:
        body, returns = body.rsplit(" -> ", 1)
    if not (body.startswith("(") and body.endswith(")")):
        return None
    return ParsedSig("", body[1:-1].strip(), _norm_space(returns))


def _parse_params(param_str: str) -> list[Param]:
    kind = "pos"
    params: list[Param] = []
    for raw in _split_top(param_str):
        if raw == "*":
            kind = "kwonly"
            continue
        if raw.startswith("**"):
            params.append(Param(raw[2:].strip(), None, None, "var_kw"))
            continue
        if raw.startswith("*"):
            params.append(Param(raw[1:].strip(), None, None, "var_pos"))
            continue
        default = None
        if "=" in raw:
            left, right = raw.split("=", 1)
            default = _norm_default(right)
            raw = left.strip()
        annotation = None
        if ":" in raw:
            name, ann = raw.split(":", 1)
            annotation = _norm_ann(ann)
        else:
            name = raw
        params.append(Param(name.strip(), annotation, default, kind))
    return params


def _split_top(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for char in text:
        if char in "[(":
            depth += 1
        elif char in "])":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            continue
        buf.append(char)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _ann_of(annotation: object) -> str:
    if annotation is type(None):
        return "None"
    text = getattr(annotation, "__name__", "")
    if text and not getattr(annotation, "__origin__", None):
        return str(text)
    rendered = str(annotation).replace("typing.", "").replace("builtins.", "")
    return _norm_ann(rendered)


def _default_of(value: object) -> str:
    if isinstance(value, str):
        return repr(value)
    return _norm_default(repr(value))


def _norm_default(text: str) -> str:
    value = text.strip().replace("'", '"')
    if value in {"None", "True", "False"}:
        return value
    return value


def _norm_ann(text: str) -> str:
    return re.sub(r"\s+", "", text.strip())


def _norm_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _ann_match(expected: str, actual: str) -> bool:
    left = _erase_generics(_norm_ann(expected).replace('"', "").replace("'", ""))
    right = _erase_generics(_norm_ann(actual).replace('"', "").replace("'", ""))
    if left == right:
        return True
    if right.startswith(left) and (len(right) == len(left) or right[len(left)] in "[|"):
        return True
    if "[" not in left and left.split(".")[-1] == right.split(".")[-1]:
        return True
    return False


def _erase_generics(text: str) -> str:
    while "[" in text:
        erased = re.sub(r"\[[^\[\]]*\]", "", text)
        if erased == text:
            break
        text = erased
    return text


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    kept: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            kept.append(item)
    return kept
