"""Guardrail checks. Every decision includes the reason it fired or passed."""

from __future__ import annotations

import re
from pathlib import Path

from flowsmith.models import GuardrailDecision
from flowsmith.policy import Policy

_ARG = re.compile(r"[A-Za-z0-9_./=,@+-]+")


def decision(
    name: str,
    *,
    allowed: bool,
    reason: str,
    fired: bool | None = None,
    iteration: int | None = None,
) -> GuardrailDecision:
    return GuardrailDecision(
        name=name,
        fired=fired if fired is not None else not allowed,
        allowed=allowed,
        reason=reason,
        iteration=iteration,
    )


def glob_match(path: str, pattern: str) -> bool:
    """Match a relative posix path. ``**`` may cover zero or more directories."""
    path = path.strip("/")
    pattern = pattern.strip("/")
    regex: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            regex.append(".*")
            index += 2
            if index < len(pattern) and pattern[index] == "/":
                index += 1
            continue
        char = pattern[index]
        regex.append("[^/]*" if char == "*" else re.escape(char))
        index += 1
    regex.append("$")
    return re.fullmatch("".join(regex), path) is not None


def _matches_any(path: str, patterns: list[str]) -> bool:
    return any(glob_match(path, pattern) for pattern in patterns)


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve ``relative`` and reject escapes. Raises ValueError with the reason."""
    if not relative or "\x00" in relative:
        raise ValueError("path is empty or contains a null byte")
    if relative.startswith(("/", "\\")) or ":" in relative[:3]:
        raise ValueError(f"absolute path is outside the workspace: {relative}")
    parts = Path(relative).parts
    if ".." in parts:
        raise ValueError(f"path escapes the workspace: {relative}")
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError(f"path resolves outside the workspace: {relative}")
    return candidate


def check_path(policy: Policy, root: Path, relative: str, *, write: bool) -> GuardrailDecision:
    name = "path_allowlist"
    try:
        resolved = resolve_inside(root, relative)
        rel = resolved.relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        return decision(name, allowed=False, reason=str(exc))
    if _matches_any(rel, policy.deny_globs):
        return decision(name, allowed=False, reason=f"{rel} matches a deny glob")
    if write and not _matches_any(rel, policy.allow_write_globs):
        return decision(name, allowed=False, reason=f"{rel} is outside the write allowlist")
    return decision(name, allowed=True, fired=False, reason=f"{rel} is inside the workspace")


def redact(value: str) -> str:
    if len(value) <= 4:
        return "***"
    return value[:2] + "***" + value[-2:]


def check_secrets(policy: Policy, text: str, *, label: str) -> GuardrailDecision:
    findings: list[str] = []
    for pattern in policy.secret_patterns:
        match = pattern.compiled().search(text)
        if match:
            findings.append(f"{pattern.name} ({redact(match.group(0))})")
    if findings:
        return decision(
            "secret_scan",
            allowed=False,
            reason=f"{label} matched {', '.join(findings)}",
        )
    return decision(
        "secret_scan",
        allowed=True,
        fired=False,
        reason=f"{label} contained no configured secret patterns",
    )


def check_diff_size(policy: Policy, written_bytes: int, addition: int) -> GuardrailDecision:
    total = written_bytes + addition
    if total > policy.max_diff_bytes:
        return decision(
            "max_diff_bytes",
            allowed=False,
            reason=f"write of {addition} bytes would make the diff {total}, over {policy.max_diff_bytes}",
        )
    return decision(
        "max_diff_bytes",
        allowed=True,
        fired=False,
        reason=f"diff size {total} bytes is within {policy.max_diff_bytes}",
    )


def check_command(policy: Policy, argv: list[str]) -> GuardrailDecision:
    if not argv:
        return decision("command_allowlist", allowed=False, reason="empty command")
    executable = Path(argv[0]).name
    name = "python" if executable.startswith("python") else executable
    normalized = [name, *argv[1:]]
    for prefix in policy.command_allowlist:
        if normalized[: len(prefix)] != prefix:
            continue
        for arg in normalized[len(prefix) :]:
            if ".." in arg or not _ARG.fullmatch(arg):
                return decision(
                    "command_allowlist",
                    allowed=False,
                    reason=f"argument not allowed: {arg}",
                )
        shown = " ".join(prefix)
        return decision(
            "command_allowlist",
            allowed=True,
            fired=False,
            reason=f"command matches allowlist prefix '{shown}' and the environment is filtered",
        )
    return decision(
        "command_allowlist",
        allowed=False,
        reason=f"{name} is not an allowlisted command",
    )


_SQL_DENIED = re.compile(
    r"\b(insert|update|delete|drop|create|alter|copy|attach|install|load|export|pragma|call)\b",
    re.IGNORECASE,
)


def check_sql(policy: Policy, sql: str, workspace: Path) -> GuardrailDecision:
    """Read-only SQL. Quoted paths must stay inside the workspace."""
    del policy
    body = sql.strip()
    if body.endswith(";"):
        body = body[:-1].strip()
    if ";" in body:
        return decision("sql_allowlist", allowed=False, reason="only one SQL statement is allowed")
    if _SQL_DENIED.search(body):
        return decision("sql_allowlist", allowed=False, reason="statement is not read-only")
    for token in re.findall(r"""['"]([^'"]+)['"]""", body):
        if ".." in token or token.startswith("/"):
            return decision("sql_allowlist", allowed=False, reason=f"path is not inside the workspace: {token}")
        if "/" in token or token.endswith((".csv", ".parquet")):
            try:
                resolve_inside(workspace, token)
            except ValueError as exc:
                return decision("sql_allowlist", allowed=False, reason=str(exc))
    return decision("sql_allowlist", allowed=True, fired=False, reason="statement is a single read-only query")


def check_approval(*, required: bool, approved: bool, open_pr: bool) -> GuardrailDecision:
    if not required:
        return decision(
            "human_approval",
            allowed=True,
            fired=False,
            reason="Human approval is disabled in guardrails.yaml.",
        )
    if approved:
        return decision(
            "human_approval",
            allowed=True,
            fired=True,
            reason="Approved on the command line with --approve.",
        )
    if open_pr:
        return decision(
            "human_approval",
            allowed=False,
            reason="Refusing to open a GitHub pull request without --approve.",
        )
    return decision(
        "human_approval",
        allowed=False,
        reason="Pull request markdown is pending_approval. Re-run with --approve to mark it ready.",
    )


def check_tests_required(*, passed: bool, iteration: int) -> GuardrailDecision:
    if passed:
        return decision(
            "tests_required",
            allowed=True,
            fired=False,
            reason="pytest passed.",
            iteration=iteration,
        )
    return decision(
        "tests_required",
        allowed=False,
        reason="pytest failed, so the loop cannot stop and a pull request cannot be opened.",
        iteration=iteration,
    )
