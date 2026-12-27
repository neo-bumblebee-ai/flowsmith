"""The Superset bootstrap's load checks, without Docker. CI runs the real thing in `containers`."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy" / "superset"))

import bootstrap  # noqa: E402

SLUG = "northwind-warehouse"
SPEC = {"slug": SLUG, "title": "Northwind Warehouse", "charts": {"A": {}, "B": {}, "C": {}}}
CHARTS = {name: (n, 7, {"columns": [], "metrics": ["m"]}) for n, name in enumerate(SPEC["charts"], start=11)}


class FakeSuperset:
    def __init__(self, status: int = 200, landed: str = "", names: str = "ABC", broken: bool = False) -> None:
        self.status, self.landed, self.names, self.broken = status, landed, names, broken

    def page(self, path: str) -> tuple[int, str]:
        assert path == f"/superset/dashboard/{SLUG}/"
        return self.status, self.landed or path

    def call(self, path: str) -> dict:
        assert path == f"/api/v1/dashboard/{SLUG}/charts"
        if self.broken:
            raise RuntimeError(f"{path}: HTTP 404: Not found")
        return {"result": [{"id": n, "slice_name": name} for n, name in enumerate(self.names, start=11)]}


def test_a_dashboard_that_loads_has_no_problems() -> None:
    assert bootstrap.dashboard_problems(FakeSuperset(), SPEC) == ([], {"A": 11, "B": 12, "C": 13})


@pytest.mark.parametrize(
    ("superset", "expected"),
    [
        (FakeSuperset(status=500), ["dashboard page: HTTP 500"]),
        (FakeSuperset(landed="/login/"), ["dashboard page: HTTP 200 at /login/"]),
        (FakeSuperset(names="AB"), ["dashboard has 2 charts, expected 3; missing ['C']"]),
        (FakeSuperset(names="ABD"), ["dashboard has 3 charts, expected 3; missing ['C']"]),
        (FakeSuperset(status=404, broken=True), ["dashboard page: HTTP 404", "chart list:"]),
    ],
)
def test_a_dashboard_that_does_not_load_is_reported(superset: FakeSuperset, expected: list[str]) -> None:
    problems, _ = bootstrap.dashboard_problems(superset, SPEC)
    assert len(problems) == len(expected)
    for problem, wanted in zip(problems, expected, strict=True):
        assert problem.startswith(wanted)


@contextmanager
def gateway(listed: int = 3, rows: int = 5, status: int = 200, garbage: bool = False) -> Iterator[tuple[str, list]]:
    """A stand-in gateway. Records each request's path, auth headers and body for the test to check."""
    seen: list[tuple[str, str, bool, dict | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            auth = "Authorization" in self.headers or "Cookie" in self.headers
            seen.append((method, self.path, auth, body))
            if self.path == "/":
                self.send_response(302)
                self.send_header("Location", f"/superset/dashboard/{SLUG}/?standalone=1")
                self.end_headers()
                return
            reply = b"<html></html>"
            code = 200
            if self.path == f"/api/v1/dashboard/{SLUG}/charts":
                reply = json.dumps({"result": [{"id": n} for n in range(listed)]}).encode()
            elif self.path == "/api/v1/chart/data":
                code = status
                reply = b"not json" if garbage else json.dumps({"result": [{"rowcount": rows}]}).encode()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(reply)

        def do_GET(self) -> None:  # noqa: N802
            self._answer("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._answer("POST")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()


def test_visitors_run_every_chart_through_the_gateway_without_credentials() -> None:
    with gateway() as (url, seen):
        assert bootstrap.visitor_problems(url, SPEC, 4, CHARTS) == []
    assert not any(auth for _, _, auth, _ in seen)
    posts = [body for method, path, _, body in seen if method == "POST" and path == "/api/v1/chart/data"]
    assert [body["form_data"] for body in posts] == [{"slice_id": n, "dashboardId": 4} for n in (11, 12, 13)]
    assert all(body["datasource"] == {"id": 7, "type": "table"} for body in posts)


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ({"listed": 1}, ["gateway: visitors see 1 of 3 charts"]),
        ({"rows": 0}, [f"gateway / {name}: no rows" for name in "ABC"]),
        ({"status": 403}, [f"gateway / {name}: 403" for name in "ABC"]),
        ({"garbage": True}, [f"gateway / {name}: Expecting value" for name in "ABC"]),
    ],
)
def test_visitor_failures_are_reported_not_raised(server: dict, expected: list[str]) -> None:
    with gateway(**server) as (url, _):
        problems = bootstrap.visitor_problems(url, SPEC, 4, CHARTS)
    assert len(problems) == len(expected)
    for problem, wanted in zip(problems, expected, strict=True):
        assert problem.startswith(wanted)


def test_a_closed_gateway_is_reported() -> None:
    problems = bootstrap.visitor_problems("http://127.0.0.1:9", SPEC, 4, CHARTS)
    assert len(problems) == 1 and problems[0].startswith("gateway: ")


def test_flags_default_off() -> None:
    args = bootstrap.parse_args([])
    assert not args.require_stream and args.gateway is None
    args = bootstrap.parse_args(["--require-stream", "--gateway", "http://127.0.0.1:8090"])
    assert args.require_stream and args.gateway == "http://127.0.0.1:8090"


def test_ci_runs_the_demo_and_requires_both_dashboards() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    runs = [step.get("run", "") for step in workflow["jobs"]["containers"]["steps"]]
    demo = [run for run in runs if run.startswith("make demo")]
    assert len(demo) == 1
    assert "--require-stream" in demo[0] and "--gateway http://127.0.0.1:8090" in demo[0]
