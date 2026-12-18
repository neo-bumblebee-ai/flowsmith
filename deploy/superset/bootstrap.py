"""Create the Credit Risk Live dashboard from deploy/superset/dashboard.yaml.

Requires a running local Superset and SUPERSET_URL, SUPERSET_ADMIN_PASSWORD.
Does not embed those values. Not used by CI.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

import yaml


def _post(url: str, payload: dict[str, object], token: str | None = None) -> dict[str, object]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read().decode("utf-8")
    return json.loads(body) if body else {}


def main() -> None:
    base = os.environ["SUPERSET_URL"].rstrip("/")
    password = os.environ["SUPERSET_ADMIN_PASSWORD"]
    user = os.environ.get("POSTGRES_USER", "northwind")
    db_password = os.environ["POSTGRES_PASSWORD"]
    db_name = os.environ.get("POSTGRES_DB", "northwind")
    spec = yaml.safe_load(Path(__file__).with_name("dashboard.yaml").read_text(encoding="utf-8"))
    login = _post(
        f"{base}/api/v1/security/login",
        {"username": "admin", "password": password, "provider": "db", "refresh": True},
    )
    token = str(login["access_token"])
    uri = f"postgresql+psycopg2://{user}:{db_password}@127.0.0.1:5432/{db_name}"
    created = _post(
        f"{base}/api/v1/database/",
        {"database_name": spec["database"], "sqlalchemy_uri": uri},
        token,
    )
    print(json.dumps({"database": created.get("id"), "dashboard": spec["title"]}, indent=2))
    print("Chart import depends on the Superset version. The YAML file is the source of truth.")


if __name__ == "__main__":
    main()
