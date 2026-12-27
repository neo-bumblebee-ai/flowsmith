"""Publish the warehouse to Postgres and create the Superset dashboards. No model calls, no cost.

    make superset      Postgres and Superset, then this script
    make demo          the same plus the live stream; run this script again once it has events

Reads POSTGRES_* and SUPERSET_* from the environment. Safe to run again: it replaces the ``bi``
tables and updates the same dashboards. A dashboard with ``public: true`` in its YAML can be opened
without a login; the others need one. It then runs every chart's query and exits 1 if one
fails or comes back empty, or if a dashboard page does not load.

    --require-stream   also exit 1 when Credit Risk Live is skipped for want of stream data
    --gateway URL      also open the public dashboard through the gateway without a login, and
                       run every chart's query there as a visitor

The `containers` CI job runs `make demo` with both, on random passwords from make_env.py.
"""

from __future__ import annotations

import argparse
import http.client
import http.cookiejar
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bundle  # noqa: E402
import marts  # noqa: E402


def load_spec(name: str) -> dict[str, Any]:
    return yaml.safe_load((HERE / f"{name}.yaml").read_text(encoding="utf-8"))


class Superset:
    """The few REST calls this script needs, on the standard library."""

    def __init__(self, base: str, password: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.headers = {"Referer": self.base}
        login = self.call(
            "/api/v1/security/login", {"username": "admin", "password": password, "provider": "db", "refresh": False}
        )
        self.headers["Authorization"] = f"Bearer {login['access_token']}"
        token = self.call("/api/v1/security/csrf_token/")["result"]
        # Superset skips the bearer token on any endpoint the Public role may read, and would treat
        # this script as a visitor there. A session cookie is honoured everywhere.
        form = urllib.parse.urlencode({"username": "admin", "password": password, "csrf_token": token}).encode()
        login_page = urllib.request.Request(f"{self.base}/login/", data=form, headers={"Referer": self.base})
        self.opener.open(login_page, timeout=120).close()
        self.headers["X-CSRFToken"] = self.call("/api/v1/security/csrf_token/")["result"]

    def call(
        self, path: str, payload: Any = None, content_type: str = "application/json", method: str | None = None
    ) -> dict[str, Any]:
        data = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base + path, data=data, headers={**self.headers, "Content-Type": content_type}, method=method
        )
        try:
            with self.opener.open(request, timeout=120) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{path}: HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:600]}") from exc

    def import_assets(self, archive: bytes, db_password: str) -> None:
        boundary = uuid.uuid4().hex
        passwords = json.dumps({bundle.DATABASE_FILE: db_password})
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="passwords"\r\n\r\n{passwords}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="bundle"; filename="bundle.zip"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        ).encode() + archive
        body += f"\r\n--{boundary}--\r\n".encode()
        self.call("/api/v1/assets/import/", body, f"multipart/form-data; boundary={boundary}")

    def dataset_ids(self) -> dict[tuple[str, str], int]:
        found = self.call("/api/v1/dataset/?q=(page_size:100)")["result"]
        return {(item["schema"], item["table_name"]): item["id"] for item in found}

    def set_visibility(self, slug: str, public: bool) -> None:
        """A dashboard with no role falls back to dataset access, which visitors have none of."""
        roles = self.call("/api/v1/security/roles/?q=(page_size:100)")["result"]
        wanted = [role["id"] for role in roles if role["name"] == ("Public" if public else "Admin")]
        if len(wanted) != 1:
            raise RuntimeError("Superset has no Public or Admin role; run `superset init`")
        found = self.call(f"/api/v1/dashboard/{slug}")["result"]["id"]
        self.call(f"/api/v1/dashboard/{found}", {"roles": wanted}, method="PUT")

    def page(self, path: str) -> tuple[int, str]:
        """A page opened with the admin session: its HTTP status and the path it ended on after redirects."""
        request = urllib.request.Request(self.base + path, headers={"Referer": self.base})
        try:
            with self.opener.open(request, timeout=120) as response:
                return response.status, urllib.parse.urlsplit(response.url).path
        except urllib.error.HTTPError as exc:
            return exc.code, path

    def rows(self, dataset_id: int, query: dict[str, Any]) -> int:
        payload = {
            "datasource": {"id": dataset_id, "type": "table"},
            "queries": [query],
            "result_format": "json",
            "result_type": "full",
            "force": True,
        }
        return int(self.call("/api/v1/chart/data", payload)["result"][0]["rowcount"])


def _stream_ready(dsn: str) -> bool:
    import psycopg

    with psycopg.connect(dsn) as con:
        if con.execute("SELECT to_regclass('public.serve_exposure')").fetchone()[0] is None:
            return False
        return con.execute("SELECT COUNT(*) FROM public.serve_exposure").fetchone()[0] > 0


def dashboard_problems(superset: Superset, spec: dict[str, Any]) -> tuple[list[str], dict[str, int]]:
    """Why the dashboard would not load for a signed-in user, and its chart ids by name."""
    slug, problems = spec["slug"], []
    path = f"/superset/dashboard/{slug}/"
    status, landed = superset.page(path)
    if status != 200 or landed != path:
        problems.append(f"dashboard page: HTTP {status} at {landed}")
    try:
        found = {item["slice_name"]: item["id"] for item in superset.call(f"/api/v1/dashboard/{slug}/charts")["result"]}
    except (RuntimeError, KeyError, TypeError) as exc:
        return [*problems, f"chart list: {exc}"], {}
    missing = sorted(set(spec["charts"]) - set(found))
    if missing or len(found) != len(spec["charts"]):
        problems.append(f"dashboard has {len(found)} charts, expected {len(spec['charts'])}; missing {missing}")
    return problems, found


def _visit(base: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    """GET, or POST JSON, as a visitor: no cookie, no token. Raises on any failure."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if payload is None else {"Content-Type": "application/json"}
    with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=headers), timeout=120) as r:
        body = r.read()
        return body if path == "/" else json.loads(body)


def visitor_problems(
    gateway: str, spec: dict[str, Any], dashboard_id: int, charts: dict[str, tuple[int, int, dict[str, Any]]]
) -> list[str]:
    """Why a visitor with no login could not use the public dashboard through the gateway.

    ``charts`` maps each chart's name to its chart id, dataset id and query. Each query is sent the
    way the page sends it, naming the dashboard and chart, and must come back with rows.
    """
    base, slug, problems = gateway.rstrip("/"), spec["slug"], []
    failures = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError)
    try:
        _visit(base, "/")
        listed = len(_visit(base, f"/api/v1/dashboard/{slug}/charts")["result"])
        if listed != len(spec["charts"]):
            problems.append(f"gateway: visitors see {listed} of {len(spec['charts'])} charts")
    except failures as exc:
        return [f"gateway: {getattr(exc, 'code', None) or exc}"]
    for title, (chart_id, dataset_id, query) in charts.items():
        payload = {
            "datasource": {"id": dataset_id, "type": "table"},
            "form_data": {"slice_id": chart_id, "dashboardId": dashboard_id},
            "queries": [query],
            "result_format": "json",
            "result_type": "full",
        }
        try:
            rows = int(_visit(base, "/api/v1/chart/data", payload)["result"][0]["rowcount"])
            problem = "" if rows else "no rows"
        except failures as exc:
            problem = str(getattr(exc, "code", None) or exc)
        if problem:
            problems.append(f"gateway / {title}: {problem}")
    return problems


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--require-stream", action="store_true", help="fail if Credit Risk Live is skipped")
    parser.add_argument("--gateway", metavar="URL", help="check the public dashboard through this gateway")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    env = os.environ
    user, name = env.get("POSTGRES_USER", "northwind"), env.get("POSTGRES_DB", "northwind")
    password = env["POSTGRES_PASSWORD"]
    dsn = f"postgresql://{quote(user)}:{quote(password, safe='')}@127.0.0.1:5432/{quote(name)}"

    with tempfile.TemporaryDirectory(prefix="northwind-superset-") as tmp:
        tables = marts.extract(Path(tmp))
    marts.grant_reader(dsn, env["BI_READER_PASSWORD"])
    counts = marts.publish(tables, dsn)
    print(f"published {sum(counts.values()):,} rows in {len(counts)} tables to the {marts.SCHEMA} schema")

    warehouse = load_spec("warehouse")
    for table, item in warehouse["tables"].items():
        item["columns"] = tables[table]["columns"]
    specs = [warehouse]
    failed = 0
    if _stream_ready(dsn):
        specs.append(load_spec("credit_risk_live"))
    elif args.require_stream:
        failed += 1
        print("FAIL Credit Risk Live: no stream data in public.serve_exposure")
    else:
        print("Credit Risk Live skipped: no stream data yet (run `make demo`, then this script again)")

    base = env.get("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    superset = Superset(base, env["SUPERSET_ADMIN_PASSWORD"])
    # Superset reaches Postgres by its compose service name, as the read-only login. The password is
    # sent beside the bundle.
    uri = f"postgresql+psycopg2://{marts.READER}:XXXXXXXXXX@postgres:5432/{quote(name)}"
    for spec in specs:
        superset.import_assets(bundle.build(spec, uri), env["BI_READER_PASSWORD"])
        superset.set_visibility(spec["slug"], spec.get("public", False))
        ids = superset.dataset_ids()
        queries = {}
        for title, chart in spec["charts"].items():
            query = bundle.chart_query(chart, spec["tables"][chart["table"]])
            try:
                queries[title] = ids[spec["schema"], chart["table"]], query
                rows = superset.rows(*queries[title])
                problem = "" if rows else "no rows"
            except (RuntimeError, KeyError) as exc:
                problem = str(exc)
            if problem:
                failed += 1
                print(f"FAIL {spec['title']} / {title}: {problem}")
        problems, chart_ids = dashboard_problems(superset, spec)
        if args.gateway and spec.get("public", False):
            dashboard_id = superset.call(f"/api/v1/dashboard/{spec['slug']}")["result"]["id"]
            visits = {title: (chart_ids[title], *queries[title]) for title in queries if title in chart_ids}
            problems += visitor_problems(args.gateway, spec, dashboard_id, visits)
        for problem in problems:
            failed += 1
            print(f"FAIL {spec['title']}: {problem}")
        print(f"{spec['title']}: {len(spec['charts'])} charts at {base}/superset/dashboard/{spec['slug']}/")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
