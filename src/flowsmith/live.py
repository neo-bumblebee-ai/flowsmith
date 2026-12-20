"""Live-model helpers and the hidden-test contract check.

Dev is the role that writes warehouse code. The reference pytest files are
the grading oracle and are not sent to any role. A missing public name is
reported before pytest, in the same words as a collection ImportError.
"""

from __future__ import annotations

import importlib
import re
import shutil
import sys
import threading
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from flowsmith.catalog import SCENARIOS, Scenario
from flowsmith.lessons import Lessons
from flowsmith.models import GuardrailDecision, SpecDoc, SpecReport
from flowsmith.policy import Policy
from flowsmith.skills import Skill

if TYPE_CHECKING:
    from flowsmith.providers import LLMProvider

FAILURE_LIMIT = 1600
LIVE_MAX_TOKENS = 100_000
warehouse_import_lock = threading.Lock()
LIVE_PLAN_TOKENS = 200_000
LIVE_MAX_COST_USD = 3.0
LIVE_MAX_ITERATIONS = 8

_CODER_SYSTEM = (
    "You are the coder in FlowSmith. Write complete Python files for a DuckDB warehouse. "
    "Do not invent credentials. Do not call the network. "
    "Reply with one JSON object and no markdown fence. "
    'JSON shape: {"summary": str, "files": [{"path": str, "content": str}]}. '
    "Each content value is the full file."
)


def interface_contract(body: str) -> str:
    """Return the ``## Interface contract`` section verbatim, without the rest of the spec."""
    marker = "## Interface contract"
    start = body.find(marker)
    if start == -1:
        return ""
    lines = body[start:].splitlines()
    kept = [lines[0]]
    for line in lines[1:]:
        if line.startswith("## ") and not line.startswith("### "):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def spec_without_contract(body: str) -> str:
    contract = interface_contract(body)
    if not contract:
        return body.strip()
    return body.replace(contract, "").strip()


def coder_system(skills: list[Skill], contract: str = "") -> str:
    """Stable system prefix. Skills and the interface contract stay byte-for-byte across retries."""
    parts = [_CODER_SYSTEM, "", "Skills:"]
    for skill in sorted(skills, key=lambda item: item.name):
        if skill.name == "pytest-writer":
            continue
        parts.append(f"## {skill.name} v{skill.version}")
        parts.append(skill.body.strip())
    if contract.strip():
        parts.append("")
        parts.append(contract.strip())
    return "\n".join(parts)


def coder_user(spec: SpecDoc, files: list[str], plan: str, failure: str) -> str:
    """Variable part of the coder call: spec, target paths, and the last failure.

    The interface contract is not repeated here. It lives in the system prefix.
    """
    listing = "\n".join(f"- {path}" for path in files)
    body = spec_without_contract(spec.body)
    return (
        f"Spec id: {spec.id}\n"
        f"Title: {spec.title}\n\n"
        f"Write only these files:\n{listing}\n\n"
        f"Plan: {plan}\n\n"
        f"Spec:\n{body}\n\n"
        f"Test failure:\n{failure or '(none)'}"
    )


def truncate_pytest(output: str, limit: int = FAILURE_LIMIT) -> str:
    """Keep collection errors and failing tests. Drop the passing progress noise.

    ImportError during collection has no FAILED line. Those traceback lines,
    including the import statement, are kept.
    """
    kept: list[str] = []
    capture = False
    for raw in output.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if len(stripped) <= 6 and set(stripped) <= set("FEs.x"):
            continue
        is_error = (
            "ERROR" in stripped
            or "ImportError" in stripped
            or "Traceback" in stripped
            or stripped.startswith("E ")
            or "Error" in stripped
            or ".py:" in stripped
            or stripped.startswith("from ")
            or stripped.startswith("import ")
        )
        if is_error:
            capture = True
            kept.append(stripped)
            continue
        if capture and (raw.startswith((" ", "\t")) or stripped.startswith(("from ", "import "))):
            kept.append(stripped)
            continue
        capture = False
    text = "\n".join(kept) if kept else output.strip()
    if len(text) > limit:
        return text[:limit] + "\n…(truncated)"
    return text


_TABLE_NAME = re.compile(r"^(?:stg|dim|fact|mart|serve|error|late|dq|batch|load|correction)_[A-Za-z0-9_]+$")
# Names like batch_id or load_ts match the table prefixes but are columns.
_COLUMN_SUFFIX = re.compile(r"_(?:id|ts|at|key|sk|date|time|count|status)$")


def _bullet_name(line: str) -> str | None:
    if not line.startswith("- `"):
        return None
    token = line[3:]
    name = token.split("(")[0].split(":")[0].split("`")[0].strip()
    if not name or not all(part.isidentifier() for part in name.split(".")):
        return None
    return name


def _is_table_name(name: str, line: str) -> bool:
    head = name.split(".", 1)[0]
    # A signature such as `load_rules(path: Path)` is a function, even when the name starts with load_.
    if f"`{name}(" in line or f"`{head}(" in line:
        return False
    return bool(_TABLE_NAME.match(head) or _TABLE_NAME.match(name))


def contract_files(contract: str) -> dict[str, list[str]]:
    """Map ``warehouse/module.py`` to public names under that heading.

    Table and column bullets are not public names. ``error_reject`` is a table,
    not a function Dev has to export.
    """
    current: str | None = None
    found: dict[str, list[str]] = {}
    for raw in contract.splitlines():
        line = raw.strip()
        if line.startswith("### ") and line.endswith(".py"):
            current = line[4:].strip()
            found.setdefault(current, [])
            continue
        if current is None:
            continue
        name = _bullet_name(line)
        if name is None or _is_table_name(name, line):
            continue
        found[current].append(name)
    return found


def contract_symbols(contract: str) -> dict[str, list[str]]:
    """Map ``warehouse.module`` to public names declared under a ``### file.py`` heading."""
    mapped: dict[str, list[str]] = {}
    for path, names in contract_files(contract).items():
        module = path[: -len(".py")].replace("/", ".") if path.endswith(".py") else path.replace("/", ".")
        mapped[module] = names
    return mapped


def declared_tables(spec_body: str) -> set[str]:
    """Tables the spec text names, including ``stg_<extract>`` for a staging spec.

    This is parsed from the spec. It is not an LLM judgment.
    """
    section = interface_contract(spec_body)
    names = {name for name, _columns in interface_tables(section)}
    for match in re.finditer(
        r"\b((?:stg|dim|fact|mart|serve|error|late|dq|batch|correction)_[A-Za-z0-9_]+)\b",
        spec_body,
    ):
        names.add(match.group(1))
    if re.search(r"\bstg_<|\bstg_|stage_all|stage_file", spec_body):
        for match in re.finditer(r"extract name:\s*([a-z0-9_, ]+)", section, re.IGNORECASE):
            for token in re.findall(r"[a-z][a-z0-9_]*", match.group(1)):
                names.add(f"stg_{token}")
    return names


def interface_tables(contract: str) -> list[tuple[str, list[str]]]:
    """Return ``(table, columns)`` pairs mentioned in an interface section."""
    tables: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for raw in contract.splitlines():
        line = raw.strip()
        name = _bullet_name(line)
        if name is None or not _is_table_name(name, line):
            continue
        head = name.split(".", 1)[0]
        if head in seen:
            continue
        seen.add(head)
        columns: list[str] = []
        # After an explicit "columns:" every backticked name is a column, even one
        # such as batch_id or load_ts that looks like a table name.
        marker = re.search(r"\bcolumns?\b\s*:?", line)
        listed = marker is not None and marker.start() > line.find(f"`{name}`")
        segment = line[marker.end() :] if listed and marker is not None else line
        for match in re.finditer(r"`([A-Za-z_][A-Za-z0-9_]*)`", segment):
            column = match.group(1)
            if column == head or column in columns:
                continue
            if not listed and _TABLE_NAME.match(column) and not _COLUMN_SUFFIX.search(column):
                continue
            columns.append(column)
        tables.append((head, columns[:16]))
    return tables


def _files_from_yaml(contract: str) -> dict[str, list[str]]:
    data = yaml.safe_load(contract) or {}
    if not isinstance(data, dict):
        return {}
    found: dict[str, list[str]] = {}
    for module in data.get("modules") or []:
        if not isinstance(module, dict):
            continue
        path = str(module.get("path") or "")
        names = [str(item) for item in module.get("names") or []]
        if path:
            found[path] = names
    return found


def _module_name(relative: str) -> str:
    stem = relative[: -len(".py")] if relative.endswith(".py") else relative
    return stem.replace("/", ".")


def _has_name(module: object, name: str) -> bool:
    if "." not in name:
        return hasattr(module, name)
    owner_name, attr = name.split(".", 1)
    owner = getattr(module, owner_name, None)
    return owner is not None and hasattr(owner, attr)


def missing_contract_names(workspace: Path, contract: str) -> str:
    """Import each contract module and report missing public names.

    This runs before pytest so a collection ImportError does not spend a test round.
    The message is the failure text sent back to Dev. A YAML contract starts with
    ``modules:``; a markdown interface section is parsed by headings.
    """
    files = _files_from_yaml(contract) if contract.lstrip().startswith("modules:") else contract_files(contract)
    problems: list[str] = []
    inserted = False
    if str(workspace) not in sys.path:
        sys.path.insert(0, str(workspace))
        inserted = True
    removed = {
        key: sys.modules.pop(key) for key in list(sys.modules) if key == "warehouse" or key.startswith("warehouse.")
    }
    try:
        for relative, names in files.items():
            module_name = _module_name(relative)
            path = workspace / relative
            if not path.is_file():
                for name in names:
                    leaf = name.split(".", 1)[0]
                    problems.append(f"ImportError: cannot import name {leaf!r} from {module_name!r}")
                    problems.append(f"from {module_name} import {leaf}")
                continue
            try:
                module = importlib.import_module(module_name)
            except Exception as exc:
                leaf = names[0].split(".", 1)[0] if names else module_name
                problems.append(
                    f"ImportError: cannot import name {leaf!r} from {module_name!r} ({type(exc).__name__}: {exc})"
                )
                problems.append(f"from {module_name} import {leaf}")
                continue
            for name in names:
                if _has_name(module, name):
                    continue
                leaf = name.split(".", 1)[0]
                problems.append(f"ImportError: cannot import name {leaf!r} from {module_name!r}")
                problems.append(f"from {module_name} import {leaf}")
    finally:
        for key in list(sys.modules):
            if key == "warehouse" or key.startswith("warehouse."):
                sys.modules.pop(key, None)
        sys.modules.update(removed)
        if inserted and str(workspace) in sys.path:
            sys.path.remove(str(workspace))
    return "\n".join(problems)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def estimate_live_call(
    spec: SpecDoc,
    skills: list[Skill],
    scenario: Scenario,
    max_output_tokens: int,
) -> dict[str, object]:
    """Token estimate for the first coder call. Does not call a model."""
    contract = interface_contract(spec.body)
    system = coder_system(skills, contract)
    user = coder_user(spec, list(scenario.files), scenario.summary, "")
    prompt_tokens = estimate_tokens(system + user)
    return {
        "id": spec.id,
        "input_tokens_estimate": prompt_tokens,
        "max_output_tokens": max_output_tokens,
        "upper_bound_tokens": prompt_tokens + max_output_tokens,
        "note": "Character-length estimate of the first coder call. No model was contacted.",
    }


def _scenario_order() -> list[str]:
    return list(SCENARIOS)


def module_ownership(spec_id: str) -> tuple[list[str], list[str]]:
    """Prior-spec files that already exist, and the files this spec must create."""
    order = _scenario_order()
    if spec_id not in order:
        return [], []
    index = order.index(spec_id)
    prior: list[str] = []
    for earlier in order[:index]:
        for relative in SCENARIOS[earlier].files:
            if relative not in prior:
                prior.append(relative)
        for relative in SCENARIOS[earlier].tests:
            if relative.endswith("conftest.py") or relative in prior:
                continue
            if relative not in prior:
                prior.append(relative)
    own = [relative for relative in SCENARIOS[spec_id].files if relative not in prior]
    return prior, own


def seed_missing_dependencies(
    workspace: Path,
    reference: Path,
    spec_id: str,
    planned_ids: set[str],
    *,
    force: bool = False,
    overwrite: bool = False,
) -> list[str]:
    """Copy golden modules from earlier specs into this workspace.

    ``overwrite`` replaces a prior module with the reference copy. Files this
    spec creates are left untouched.
    """
    order = _scenario_order()
    index = order.index(spec_id)
    copied: list[str] = []
    for earlier in order[:index]:
        if earlier in planned_ids and not force:
            continue
        relatives = list(SCENARIOS[earlier].files) + [
            path for path in SCENARIOS[earlier].tests if not path.endswith("conftest.py")
        ]
        for relative in relatives:
            source = reference / relative
            target = workspace / relative
            if not source.is_file():
                continue
            if target.exists() and not overwrite:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied.append(relative)
    conftest = reference / "tests" / "conftest.py"
    dest = workspace / "tests" / "conftest.py"
    owned_tests = set(SCENARIOS[spec_id].tests)
    # The harness copies this spec's own tests with a budgeted write. Seeding
    # them first would drop that step from the mock eval.
    if conftest.is_file() and "tests/conftest.py" not in owned_tests and (overwrite or not dest.exists()):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(conftest, dest)
        copied.append("tests/conftest.py")
    return copied


def seeded_module_source(workspace: Path, spec_id: str) -> str:
    """Full source of the golden modules this spec calls and must not edit."""
    prior, _creates = module_ownership(spec_id)
    chunks: list[str] = []
    for relative in prior:
        if not relative.endswith(".py"):
            continue
        path = workspace / relative
        if not path.is_file():
            continue
        chunks.append(f"### {relative}\n{path.read_text(encoding='utf-8')}")
    if not chunks:
        return ""
    return (
        "## Seeded prior modules (read-only)\n"
        "Call these. Do not edit them. Their behavior is this source, not only the signature.\n\n" + "\n\n".join(chunks)
    )


def build_token_budget(path: Path | None = None) -> int:
    """Live build-token cap. ``flowsmith.toml`` ``[budget]`` overrides the default."""
    if path is not None and path.is_file():
        loaded = tomllib.loads(path.read_text(encoding="utf-8"))
        budget = loaded.get("budget") or {}
        if isinstance(budget, dict) and budget.get("build_token_budget"):
            return int(budget["build_token_budget"])
    return LIVE_MAX_TOKENS


def describe_seeded_warehouse(workspace: Path, spec_id: str) -> str:
    """DESCRIBE tables built from the golden prior-spec modules and fixture CSVs."""
    note = (
        "stg_* columns are VARCHAR because staging loads CSVs with all_varchar=true. "
        "Compare numbers and dates with TRY_CAST(column AS DOUBLE) or TRY_CAST(column AS TIMESTAMP). "
        "Do not compare a VARCHAR column to an integer.\n"
        "Join paths with pathlib.Path. Wrap a str in Path before /: Path(directory) / name. "
        "str / str raises TypeError.\n"
        "SCD2 dimension columns are named exactly as this DESCRIBE shows, including effective_from and effective_to. "
        "Do not look up effective_from on a table or column that is not listed."
    )
    header = "## Current warehouse schema\n" + note
    if not (workspace / "warehouse" / "staging.py").is_file():
        return header + "\nNo prior tables yet. This spec creates the first warehouse modules."
    db = workspace / ".schema_probe.duckdb"
    inserted = False
    with warehouse_import_lock:
        if str(workspace) not in sys.path:
            sys.path.insert(0, str(workspace))
            inserted = True
        removed = {
            key: sys.modules.pop(key) for key in list(sys.modules) if key == "warehouse" or key.startswith("warehouse.")
        }
        lines: list[str] = []
        try:
            from warehouse.sqlutil import connect
            from warehouse.staging import stage_all

            con = connect(db)
            stage_all(con, workspace / "data")
            if (workspace / "warehouse" / "dims.py").is_file():
                from warehouse.dims import build_dimensions

                build_dimensions(con)
            if (workspace / "warehouse" / "facts.py").is_file():
                try:
                    from warehouse.facts import load_claims, load_premiums

                    load_premiums(con, "schema-probe")
                    load_claims(con, "schema-probe")
                except Exception:
                    pass
            for (name,) in con.execute("SHOW TABLES").fetchall():
                columns = con.execute(f"DESCRIBE {name}").fetchall()
                rendered = ", ".join(f"{row[0]} {row[1]}" for row in columns)
                lines.append(f"{name}: {rendered}")
            con.close()
        except Exception as exc:
            lines = [f"(schema probe failed: {type(exc).__name__}: {exc})"]
        finally:
            for key in list(sys.modules):
                if key == "warehouse" or key.startswith("warehouse."):
                    sys.modules.pop(key, None)
            sys.modules.update(removed)
            if inserted and str(workspace) in sys.path:
                sys.path.remove(str(workspace))
            for suffix in ("", ".wal"):
                probe = Path(str(db) + suffix) if suffix else db
                if probe.is_file():
                    probe.unlink()
    body = "\n".join(lines) if lines else "(no tables)"
    return header + "\n" + body


def live_policy(policy: Policy, *, max_tokens: int | None, max_cost_usd: float | None) -> Policy:
    """Tight caps for a live run. Explicit flags override the defaults."""
    return policy.model_copy(
        update={
            "max_iterations": LIVE_MAX_ITERATIONS,
            "max_tokens": LIVE_MAX_TOKENS if max_tokens is None else max_tokens,
            "plan_token_budget": policy.plan_token_budget or LIVE_PLAN_TOKENS,
            "max_cost_usd": LIVE_MAX_COST_USD if max_cost_usd is None else max_cost_usd,
        }
    )


async def run_spec_live(
    spec: SpecDoc,
    *,
    workspace: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills: list[Skill],
    lessons: Lessons,
    out_dir: Path,
    reference: Path,
    max_output_tokens: int,
    role_providers: dict[str, LLMProvider] | None = None,
    dev_playbook: bool = False,
    max_dev_attempts: int = 3,
    review: bool = False,
    show_tests: bool = False,
) -> tuple[SpecReport, list[GuardrailDecision]]:
    """Run the six-role team. The reference tests stay the hidden grading oracle."""
    from flowsmith.providers import LLMProvider
    from flowsmith.team import run_team

    if not isinstance(provider, LLMProvider):
        raise TypeError("provider must be an LLMProvider")
    for item in (role_providers or {}).values():
        if not isinstance(item, LLMProvider):
            raise TypeError("provider must be an LLMProvider")

    skills_dir = skills[0].path.parent.parent if skills else reference.parents[1] / "skills"
    return await run_team(
        spec,
        workspace=workspace,
        policy=policy,
        policy_path=policy_path,
        provider=provider,
        skills_dir=skills_dir,
        lessons=lessons,
        out_dir=out_dir,
        reference=reference,
        live=True,
        max_output_tokens=max_output_tokens,
        role_providers=role_providers,
        dev_playbook=dev_playbook,
        max_dev_attempts=max_dev_attempts,
        review=review,
        show_tests=show_tests,
    )
