"""Publish the warehouse to Postgres and create the Superset dashboards. No model calls, no cost.

    make superset      Postgres and Superset, then this script
    make demo          the same plus the live stream; run this script again once it has events

Reads POSTGRES_* and SUPERSET_* from the environment. Safe to run again: it replaces the ``bi``
tables and updates the same dashboards. It then runs every chart's query and exits 1 if one
fails or comes back empty. Not used by CI.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import tempfile
import urllib.error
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
        self.headers["X-CSRFToken"] = self.call("/api/v1/security/csrf_token/")["result"]

    def call(self, path: str, payload: Any = None, content_type: str = "application/json") -> dict[str, Any]:
        data = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base + path, data=data, headers={**self.headers, "Content-Type": content_type}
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


def main() -> int:
    env = os.environ
    user, name = env.get("POSTGRES_USER", "northwind"), env.get("POSTGRES_DB", "northwind")
    password = env["POSTGRES_PASSWORD"]
    dsn = f"postgresql://{quote(user)}:{quote(password, safe='')}@127.0.0.1:5432/{quote(name)}"

    with tempfile.TemporaryDirectory(prefix="northwind-superset-") as tmp:
        tables = marts.extract(Path(tmp))
    counts = marts.publish(tables, dsn)
    print(f"published {sum(counts.values()):,} rows in {len(counts)} tables to the {marts.SCHEMA} schema")

    warehouse = load_spec("warehouse")
    for table, item in warehouse["tables"].items():
        item["columns"] = tables[table]["columns"]
    specs = [warehouse]
    if _stream_ready(dsn):
        specs.append(load_spec("credit_risk_live"))
    else:
        print("Credit Risk Live skipped: no stream data yet (run `make demo`, then this script again)")

    base = env.get("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    superset = Superset(base, env["SUPERSET_ADMIN_PASSWORD"])
    # Superset reaches Postgres by its compose service name. The password is sent beside the bundle.
    uri = f"postgresql+psycopg2://{quote(user)}:XXXXXXXXXX@postgres:5432/{quote(name)}"
    failed = 0
    for spec in specs:
        superset.import_assets(bundle.build(spec, uri), password)
        ids = superset.dataset_ids()
        for title, chart in spec["charts"].items():
            query = bundle.chart_query(chart, spec["tables"][chart["table"]])
            try:
                rows = superset.rows(ids[spec["schema"], chart["table"]], query)
                problem = "" if rows else "no rows"
            except (RuntimeError, KeyError) as exc:
                problem = str(exc)
            if problem:
                failed += 1
                print(f"FAIL {spec['title']} / {title}: {problem}")
        print(f"{spec['title']}: {len(spec['charts'])} charts at {base}/superset/dashboard/{spec['slug']}/")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
