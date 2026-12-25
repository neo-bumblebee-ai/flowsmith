"""Paths, commands, secrets, SQL and approval: what the guardrails block."""

from __future__ import annotations

from pathlib import Path

from flowsmith.guardrails import (
    check_approval,
    check_command,
    check_path,
    check_secrets,
    check_sql,
    check_tests_required,
    glob_match,
)
from flowsmith.policy import Policy, SecretPattern


def _policy() -> Policy:
    return Policy(
        allow_write_globs=["warehouse/**/*.py", "tests/**/*.py", "dq/**/*.yaml"],
        deny_globs=["**/.git/**", "**/.env", "**/secrets/**"],
        command_allowlist=[["python", "-m", "pytest"]],
        max_diff_bytes=1000,
        secret_patterns=[
            SecretPattern(name="aws_access_key", pattern=r"AKIA[0-9A-Z]{16}"),
            SecretPattern(name="github_token", pattern=r"ghp_[A-Za-z0-9]{20,}"),
        ],
    )


def test_globs_cover_direct_files() -> None:
    assert glob_match("warehouse/sqlutil.py", "warehouse/**/*.py")
    assert glob_match("warehouse/nested/job.py", "warehouse/**/*.py")
    assert glob_match("dq/rules.yaml", "dq/**/*.yaml")
    assert glob_match(".git/HEAD", "**/.git/**")
    assert not glob_match("warehouse/notes.md", "warehouse/**/*.py")


def test_path_allowlist_blocks_escape(tmp_path: Path) -> None:
    policy = _policy()
    outside = check_path(policy, tmp_path, "../outside.py", write=True)
    assert outside.fired and not outside.allowed
    assert "escapes" in outside.reason
    denied = check_path(policy, tmp_path, "secrets/token.py", write=True)
    assert not denied.allowed
    allowed = check_path(policy, tmp_path, "warehouse/job.py", write=True)
    assert allowed.allowed and not allowed.fired


def test_secret_scan_redacts_the_value() -> None:
    policy = _policy()
    token = "AK" + "IA" + ("B" * 16)
    found = check_secrets(policy, f"key = '{token}'", label="diff")
    assert found.fired and not found.allowed
    assert token not in found.reason
    assert "aws_access_key" in found.reason
    clean = check_secrets(policy, "limit = 100", label="diff")
    assert clean.allowed and not clean.fired


def test_command_allowlist() -> None:
    policy = _policy()
    ok = check_command(policy, ["/tmp/venv/bin/python", "-m", "pytest", "-q", "--tb=line"])
    assert ok.allowed
    blocked = check_command(policy, ["curl", "https://example.com"])
    assert blocked.fired and not blocked.allowed
    injected = check_command(policy, ["python", "-m", "pytest", "tests;rm"])
    assert not injected.allowed


def test_sql_is_read_only(tmp_path: Path) -> None:
    policy = _policy()
    (tmp_path / "data").mkdir()
    ok = check_sql(
        policy,
        "SELECT count(*) AS n FROM read_csv_auto('data/policyholders.csv')",
        tmp_path,
    )
    assert ok.allowed
    drop = check_sql(policy, "DROP TABLE fact_premium", tmp_path)
    assert not drop.allowed and "read-only" in drop.reason
    escape = check_sql(policy, "SELECT * FROM read_csv_auto('/tmp/x.csv')", tmp_path)
    assert not escape.allowed


def test_gates() -> None:
    blocked = check_approval(required=True, approved=False, open_pr=True)
    assert blocked.fired and not blocked.allowed
    ready = check_approval(required=True, approved=True, open_pr=True)
    assert ready.allowed and ready.fired
    failed = check_tests_required(passed=False, iteration=1)
    assert not failed.allowed
