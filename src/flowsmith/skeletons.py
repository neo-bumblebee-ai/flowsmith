"""Signature stubs for the two specs that kept inventing a different shape.

The bodies raise NotImplementedError. Dev replaces the bodies and keeps the signatures.
"""

from __future__ import annotations

from pathlib import Path

_QUALITY_PY = '''"""Signature stubs for warehouse.quality. Keep every signature."""

from __future__ import annotations

from pathlib import Path


def load_rules(path: Path) -> dict:
    raise NotImplementedError


def run_rules(con, rules: dict, *, as_of: str | None = None) -> list[dict]:
    raise NotImplementedError


def blocking_failures(results: list[dict]) -> list[dict]:
    raise NotImplementedError


def write_dq_results(con, results: list[dict], batch_id: str) -> None:
    raise NotImplementedError


def validate_row(row: dict, rules: list[dict]) -> list[tuple[str, str]]:
    raise NotImplementedError


def event_rules(rules: dict, event_type: str) -> list[dict]:
    raise NotImplementedError
'''

_RULES_YAML = """as_of: "2024-12-31"
tables:
  fact_credit_exposure_month:
    grain: [month_end, policyholder_id, buyer_id]
    rules:
      - id: exposure_within_limit
        type: compare
        left: utilized_amount
        op: "<="
        right: approved_limit
        unless: over_limit_flag
        severity: block
      - id: exposure_over_limit_flagged
        type: compare
        left: utilized_amount
        op: "<="
        right: approved_limit
        severity: warn
  dim_policyholder:
    rules:
      - id: policyholder_no_overlap
        type: scd2_overlap
        key: policyholder_id
        severity: block
events:
  exposure:
    rules:
      - id: exposure_within_limit
        type: compare
        left: utilized_amount
        op: "<="
        right: approved_limit
        unless: over_limit_flag
"""

_STREAMING_PY = '''"""Signature stubs for warehouse.streaming. Keep every signature."""

from __future__ import annotations

from pathlib import Path


def demo_events() -> list[dict]:
    """The seven events named by the spec. publish_demo must publish all of them."""
    return [
        {"event_id": "E1", "type": "credit_decision", "buyer_id": "BY001", "country_code": "GB",
         "industry": "timber", "decision_type": "increase", "requested_amount": 180000, "approved_amount": 150000},
        {"event_id": "E2", "type": "credit_decision", "buyer_id": "BY004", "country_code": "US",
         "industry": "agriculture", "decision_type": "cancel", "requested_amount": 20000, "approved_amount": 0},
        {"event_id": "E3", "type": "exposure", "buyer_id": "BY001", "country_code": "GB",
         "industry": "timber", "approved_limit": 150000, "utilized_amount": 90000, "over_limit_flag": False},
        {"event_id": "E4", "type": "exposure", "buyer_id": "BY009", "country_code": "FR",
         "industry": "ceramics", "approved_limit": 100, "utilized_amount": 500, "over_limit_flag": False},
        {"event_id": "E5", "type": "claim_notification", "claim_id": "CLM900", "notified_on": "2024-08-01"},
        {"event_id": "E6", "type": "premium_posting", "premium_id": "PRM900", "policy_id": "POL001",
         "written_amount": 1000},
        {"event_id": "E7", "type": "risk_grade_change", "buyer_id": "BY001", "risk_grade": "BBB"},
    ]


class FakeBroker:
    def __init__(self) -> None:
        self.topics: dict[str, list[dict]] = {}

    def publish(self, topic: str, event: dict) -> int:
        bucket = self.topics.setdefault(topic, [])
        bucket.append(event)
        return len(bucket) - 1

    def read_from(self, topic: str, offset: int) -> list[tuple[int, dict]]:
        bucket = self.topics.get(topic, [])
        return [(index, event) for index, event in enumerate(bucket) if index >= offset]


class Checkpoint:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.offset = 0
        self.processed_ids: set[str] = set()

    def save(self) -> None:
        raise NotImplementedError


class ServingStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.con = None

    def claims_on(self, day: str) -> int:
        raise NotImplementedError

    def approval_rate(self) -> dict:
        raise NotImplementedError

    def utilization(self) -> list[tuple]:
        raise NotImplementedError

    def over_limit_alerts(self) -> list[tuple]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


def publish_demo(broker, topic: str = "northwind.events") -> int:
    events = demo_events()
    for event in events:
        broker.publish(topic, event)
    return len(events)


def consume_available(
    broker,
    store,
    checkpoint,
    rules,
    *,
    topic: str = "northwind.events",
    dlq: str = "northwind.dlq",
) -> int:
    raise NotImplementedError
'''

_KAFKA_PY = '''"""Optional broker stub. Import confluent_kafka only inside the methods."""

from __future__ import annotations


class KafkaBroker:
    def __init__(self, bootstrap: str) -> None:
        self.bootstrap = bootstrap

    def publish(self, topic: str, event: dict) -> int:
        raise NotImplementedError

    def read_from(self, topic: str, offset: int) -> list[tuple[int, dict]]:
        raise NotImplementedError
'''

_POSTGRES_PY = '''"""Optional serving stub. Import psycopg only inside the constructor."""

from __future__ import annotations


def postgres_dsn() -> str | None:
    raise NotImplementedError


def connect_postgres(dsn: str | None = None):
    raise NotImplementedError


class PostgresServing:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def upsert_decision(self, event: dict) -> None:
        raise NotImplementedError

    def upsert_exposure(self, event: dict) -> None:
        raise NotImplementedError

    def upsert_claim(self, event: dict) -> None:
        raise NotImplementedError

    def upsert_premium(self, event: dict) -> None:
        raise NotImplementedError

    def upsert_grade(self, event: dict) -> None:
        raise NotImplementedError

    def record_error(self, event: dict, rule_id: str, reason: str) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError
'''

SKELETONS: dict[str, dict[str, str]] = {
    "data_quality": {
        "warehouse/quality.py": _QUALITY_PY,
        "dq/rules.yaml": _RULES_YAML,
    },
    "streaming_serving": {
        "warehouse/streaming.py": _STREAMING_PY,
        "warehouse/kafka_io.py": _KAFKA_PY,
        "warehouse/serving_postgres.py": _POSTGRES_PY,
    },
}


def ensure_skeletons(workspace: Path, spec_id: str) -> list[str]:
    """Write missing signature stubs. A file Dev already replaced is left alone."""
    written: list[str] = []
    for relative, text in SKELETONS.get(spec_id, {}).items():
        path = workspace / relative
        if path.is_file():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        written.append(relative)
    return written
