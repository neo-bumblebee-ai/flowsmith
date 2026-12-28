"""Local git branch, pull-request markdown, and an optional GitHub open."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

from flowsmith.models import GuardrailDecision, SpecReport

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "FlowSmith",
    "GIT_AUTHOR_EMAIL": "flowsmith@example.com",
    "GIT_COMMITTER_NAME": "FlowSmith",
    "GIT_COMMITTER_EMAIL": "flowsmith@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
}


def _git(workspace: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_GIT_ENV, "PATH": os.environ.get("PATH", "")}
    return subprocess.run(
        ["git", *args],
        cwd=workspace,
        env=env,
        check=check,
        capture_output=True,
        text=True,
    )


def init_baseline(workspace: Path) -> None:
    _git(workspace, "init", "-b", "main")
    _git(workspace, "config", "user.email", "flowsmith@example.com")
    _git(workspace, "config", "user.name", "FlowSmith")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-m", "baseline: Northwind Assurance skeleton")


def changed_paths(workspace: Path) -> list[str]:
    """Paths added, changed or deleted since the last commit, as ``git add -A`` sees them."""
    _git(workspace, "add", "-A")
    out = _git(workspace, "diff", "--cached", "--name-only", "--no-renames", "-z").stdout
    return sorted(path for path in out.split("\0") if path)


def commit_spec(workspace: Path, branch: str, spec_id: str, summary: str) -> str:
    _git(workspace, "checkout", "-B", branch)
    _git(workspace, "add", "-A")
    status = _git(workspace, "status", "--porcelain")
    if not status.stdout.strip():
        return ""
    _git(workspace, "commit", "-m", f"feat: {spec_id}\n\n{summary}")
    diff = _git(workspace, "diff", "main...HEAD")
    return diff.stdout


def render_pr(
    *,
    title: str,
    reports: list[SpecReport],
    decisions: list[GuardrailDecision],
    approval: GuardrailDecision,
    branch: str,
) -> str:
    passed = sum(1 for report in reports if report.passed)
    lines = [
        f"# {title}",
        "",
        f"Status: {'ready' if approval.allowed else 'pending_approval'}",
        f"Branch: `{branch}`",
        "",
        "FlowSmith built this branch from data-engineering specs. "
        "Opening a GitHub pull request stays behind `--open-pr` and the approval gate.",
        "",
        "## Specs",
        "",
        "| Spec | Result | Iterations | Steps | Cost USD | Stop |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for report in reports:
        result = "pass" if report.passed else "fail"
        lines.append(
            f"| {report.id} | {result} | {report.iterations} | {report.steps} | "
            f"{report.cost_usd:.4f} | {report.stop_reason} |"
        )
    lines.extend(["", f"Pass rate: {passed}/{len(reports)}", "", "## Guardrails", ""])
    lines.append("| Guardrail | Result | Reason |")
    lines.append("| --- | --- | --- |")
    for item in decisions:
        result = "allow" if item.allowed else "block"
        lines.append(f"| {item.name} | {result} | {item.reason} |")
    lines.extend(["", f"Approval: {approval.reason}", ""])
    return "\n".join(lines)


def push_and_open(
    *,
    workspace: Path,
    branch: str,
    title: str,
    body: str,
    repo: str,
    token: str,
    opener: Any | None = None,
    runner: Any | None = None,
) -> str:
    """Push the branch and open a pull request. The token is not written to the trace."""
    remote = f"https://github.com/{repo}.git"
    command = [
        "git",
        "-c",
        f"http.extraheader=AUTHORIZATION: bearer {token}",
        "push",
        remote,
        f"HEAD:refs/heads/{branch}",
    ]
    run = runner or subprocess.run
    completed = run(
        command,
        cwd=workspace,
        env={**os.environ, **_GIT_ENV},
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").replace(token, "***")
        raise RuntimeError(f"git push failed: {detail}")
    payload = json.dumps({"title": title, "head": branch, "base": "main", "body": body}).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/pulls",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "flowsmith",
        },
        method="POST",
    )
    post = opener or urllib.request.urlopen
    with post(request, timeout=60) as response:
        data = json.loads(response.read().decode("utf-8"))
    return str(data.get("html_url", ""))
