"""Dev build playbook and the validate-before-write loop.

The loop runs when Dev's provider is Ollama or flowsmith.toml sets
``roles.dev.skill`` to ``dev_build``. The mock provider does not enter it.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable
from importlib.resources import files

import yaml

from flowsmith.aliases import canonical_skill
from flowsmith.lint import lint_source

PLAYBOOK_NAME = "dev_build"
_VALIDATE_LIMIT = 3
_ALLOWED_ROOTS = {"duckdb", "warehouse"}


def dev_playbook_enabled(provider: str, skill: str = "") -> bool:
    """True when Dev should receive dev_build and the validator."""
    return provider == "ollama" or canonical_skill(skill) == PLAYBOOK_NAME


def load_playbook() -> str:
    return files("flowsmith.skills.playbooks").joinpath("dev_build.md").read_text(encoding="utf-8")


def render_dev_playbook(contract: str) -> str:
    """Fill the interface section from the contract Ava just wrote."""
    text = load_playbook()
    block = "```yaml\n" + contract.strip() + "\n```"
    marker = "<!-- CONTRACT -->"
    if marker in text:
        return text.replace(marker, block)
    return text + "\n\n## Interface contract\n\n" + block


def contract_module_names(contract: str) -> dict[str, list[str]]:
    """Map a contract.yaml module path to the public names Dev must define."""
    try:
        loaded = yaml.safe_load(contract) or {}
    except yaml.YAMLError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    found: dict[str, list[str]] = {}
    for module in loaded.get("modules") or []:
        if isinstance(module, dict) and module.get("path"):
            found[str(module["path"])] = [str(name) for name in (module.get("names") or [])]
    return found


def validate_candidate(path: str, content: str, required_names: list[str]) -> list[str]:
    """Static checks the harness runs before the write tool. No model call."""
    errors: list[str] = []
    relative = path.replace("\\", "/").lstrip("/")
    if not relative.startswith("warehouse/") or not relative.endswith(".py"):
        errors.append(f"{relative} is outside warehouse/")
    if "tests/" in relative or relative.startswith("tests"):
        errors.append("tests/ is the hidden oracle and cannot be edited")
    errors.extend(stub_errors(content))
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        return errors + [f"syntax: {exc.msg} at line {exc.lineno}"]
    defined = _defined(tree)
    for name in required_names:
        if name not in defined:
            errors.append(f"missing contract name {name}")
    allowed = _ALLOWED_ROOTS | set(sys.stdlib_module_names)
    for root in _import_roots(tree):
        if root not in allowed:
            errors.append(f"import not allowed: {root}")
    return errors


def polish(
    path: str,
    first: str,
    required_names: list[str],
    revise: Callable[[str, list[str]], str],
    limit: int = _VALIDATE_LIMIT,
) -> tuple[str | None, list[str]]:
    """Return the first draft that validates, or the errors left after ``limit`` tries."""
    content = first
    errors = validate_candidate(path, content, required_names)
    if not errors:
        content, errors = lint_source(path, content)
    tries = 1
    while errors and tries < limit:
        content = revise(path, errors)
        errors = validate_candidate(path, content, required_names)
        if not errors:
            content, errors = lint_source(path, content)
        tries += 1
    if errors:
        return None, errors
    return content, []


def stub_errors(content: str) -> list[str]:
    """Reject placeholder bodies before they are written.

    A Protocol method may use ``...``. A real function may not.
    """
    errors: list[str] = []
    lowered = content.lower()
    if "implementation here" in lowered:
        errors.append("placeholder: implementation here")
    if re.search(r"\bTODO\b", content):
        errors.append("placeholder: TODO")
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return errors
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if _is_protocol(node):
                continue
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _stub_body(item):
                    errors.append(f"stub body: {item.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _stub_body(node):
            errors.append(f"stub body: {node.name}")
    return errors


def _is_protocol(node: ast.ClassDef) -> bool:
    for base in node.bases:
        if isinstance(base, ast.Name) and base.id == "Protocol":
            return True
        if isinstance(base, ast.Attribute) and base.attr == "Protocol":
            return True
    return False


def _stub_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1:
        return not body
    statement = body[0]
    if isinstance(statement, ast.Pass):
        return True
    if (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and statement.value.value is Ellipsis
    ):
        return True
    return (
        isinstance(statement, ast.Raise)
        and isinstance(statement.exc, ast.Call)
        and isinstance(statement.exc.func, ast.Name)
        and statement.exc.func.id == "NotImplementedError"
    )


def _defined(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _import_roots(tree: ast.AST) -> list[str]:
    roots: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level and not node.module:
                roots.append("warehouse")
                continue
            if node.module:
                roots.append(node.module.split(".")[0])
    return roots
