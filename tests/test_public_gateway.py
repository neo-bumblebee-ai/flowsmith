"""What a visitor from the internet can reach. Runs without Docker."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))

import make_env  # noqa: E402

SLUG = "northwind-warehouse"
TEMPLATE = (ROOT / "deploy" / "gateway" / "default.conf.template").read_text(encoding="utf-8")
_MAP = re.search(r'map "\$request_method \$uri" \$allowed \{(.*?)\n\}', TEMPLATE, re.S).group(1)
RULES = [
    re.compile(rule.replace("${PUBLIC_DASHBOARD}", SLUG).replace(r"\z", r"\Z"))
    for rule in re.findall(r'"~(.+?)" 1;', _MAP)
]


def _allowed(method: str, path: str) -> bool:
    return any(rule.search(f"{method} {path}") for rule in RULES)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", f"/superset/dashboard/{SLUG}/"),
        ("GET", f"/api/v1/dashboard/{SLUG}"),
        ("GET", "/api/v1/dashboard/1/charts"),
        ("POST", "/api/v1/chart/data"),
        ("POST", "/api/v1/dashboard/1/filter_state"),
        ("GET", "/static/assets/main.js"),
    ],
)
def test_the_dashboard_works(method: str, path: str) -> None:
    assert _allowed(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/login/"),
        ("POST", "/login/"),
        ("POST", "/api/v1/security/login"),
        ("GET", "/api/v1/security/roles/"),
        ("GET", "/api/v1/database/"),
        ("GET", "/api/v1/dashboard/"),
        ("PUT", "/api/v1/dashboard/1"),
        ("DELETE", "/api/v1/dashboard/1"),
        ("POST", "/api/v1/sqllab/execute/"),
        ("GET", "/superset/dashboard/credit-risk-live/"),
        ("GET", "/superset/welcome/"),
        ("GET", "/users/list/"),
        ("POST", "/static/x.js"),
        ("POST", "/api/v1/chart/data\n"),
        ("POST", "/api/v1/chart/data\r\nX: 1"),
    ],
)
def test_everything_else_is_closed(method: str, path: str) -> None:
    assert not _allowed(method, path)


def test_every_rule_is_anchored_and_unlisted_paths_get_404() -> None:
    assert RULES and all(rule.pattern.startswith("^") and rule.pattern.endswith(r"\Z") for rule in RULES)
    assert re.search(r"default 0;", _MAP)
    for block in re.findall(r"location [^{]+\{.*?\n    \}", TEMPLATE, re.S):
        if "proxy_pass" in block:
            assert "if ($allowed = 0) { return 404; }" in block


def test_ports_stay_on_loopback() -> None:
    compose = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:"), name


def test_only_the_warehouse_dashboard_is_public() -> None:
    folder = ROOT / "deploy" / "superset"
    specs = [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.yaml"))]
    assert [spec["slug"] for spec in specs if spec.get("public")] == [SLUG]


def test_env_keeps_old_values_and_gains_new_settings(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(make_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text("# note\nA=replace-me\nB=replace-me\n", encoding="utf-8")
    (tmp_path / ".env").write_text("A=kept", encoding="utf-8")
    make_env.main()
    lines = (tmp_path / ".env").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "A=kept" and len(lines) == 2
    assert lines[1].startswith("B=") and "replace-me" not in lines[1]
    assert lines[1][2:] not in capsys.readouterr().out
    make_env.main()
    assert (tmp_path / ".env").read_text(encoding="utf-8").splitlines() == lines
