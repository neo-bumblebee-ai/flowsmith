"""The stream path on a real Redpanda broker and a real Postgres serving store.

This is a harness test, not a hidden test: no spec asks for Kafka or Postgres, and the reference
modules it runs (kafka_io.py, serving_postgres.py) are the Docker demo's. These tests start Docker
containers with testcontainers, so the default test run skips them.
The `containers` CI job runs them with FLOWSMITH_CONTAINERS=1. Locally:

    uv sync --extra stream --group containers
    FLOWSMITH_CONTAINERS=1 uv run pytest -m containers

With FLOWSMITH_CONTAINERS=1 a missing package or Docker daemon is an error, not a skip.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

NORTHWIND = Path(__file__).resolve().parent.parent / "examples" / "northwind"
sys.path.insert(0, str(NORTHWIND))

from warehouse.quality import load_rules  # noqa: E402
from warehouse.streaming import (  # noqa: E402
    Checkpoint,
    ServingStore,
    _open_store,
    broker_from_env,
    consume_available,
    demo_events,
    publish_demo,
)

pytestmark = [
    pytest.mark.containers,
    pytest.mark.skipif(
        os.environ.get("FLOWSMITH_CONTAINERS") != "1",
        reason="needs Docker; set FLOWSMITH_CONTAINERS=1 to run",
    ),
]

# The same images as deploy/docker-compose.yml, so CI tests what the demo runs.
REDPANDA_IMAGE = "redpandadata/redpanda:v24.2.11"
POSTGRES_IMAGE = "postgres:16.6"
DEMO_COUNT = len(demo_events())


@pytest.fixture
def rules_path() -> Path:
    return NORTHWIND / "dq" / "rules.yaml"


@pytest.fixture(scope="module")
def bootstrap() -> Iterator[str]:
    from testcontainers.community.kafka import RedpandaContainer

    # start() once, with a timeout a slow runner can meet. `with` would call start() a second time.
    redpanda = RedpandaContainer(REDPANDA_IMAGE).start(timeout=120)
    try:
        yield redpanda.get_bootstrap_server()
    finally:
        redpanda.stop()


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(POSTGRES_IMAGE, username="northwind", password="northwind-test", driver=None) as pg:
        yield pg.get_connection_url()


@pytest.fixture
def topics() -> tuple[str, str]:
    """Fresh topics per test, so no test reads another test's events."""
    suffix = uuid.uuid4().hex[:8]
    return f"northwind.events.{suffix}", f"northwind.dlq.{suffix}"


@pytest.fixture
def kafka_env(monkeypatch: pytest.MonkeyPatch, bootstrap: str) -> None:
    monkeypatch.setenv("BROKER", "kafka")
    monkeypatch.setenv("KAFKA_BOOTSTRAP", bootstrap)


def consume_until(broker, store, checkpoint_path: Path, rules, topics, expected: int) -> int:
    """A real broker can return nothing on the first poll, so keep reading until all events land."""
    topic, dlq = topics
    handled = 0
    deadline = time.monotonic() + 60
    while handled < expected and time.monotonic() < deadline:
        handled += consume_available(broker, store, Checkpoint(checkpoint_path), rules, topic=topic, dlq=dlq)
    return handled


def read_all(broker, topic: str, expected: int) -> list:
    found: list = []
    deadline = time.monotonic() + 30
    while len(found) < expected and time.monotonic() < deadline:
        found = broker.read_from(topic, 0)
    return found


def test_kafka_broker_feeds_the_duckdb_store_and_restarts_cleanly(
    kafka_env: None, tmp_path: Path, rules_path: Path, topics: tuple[str, str]
) -> None:
    topic, dlq = topics
    broker = broker_from_env()
    assert type(broker).__name__ == "KafkaBroker"
    assert publish_demo(broker, topic) == DEMO_COUNT
    store = ServingStore(tmp_path / "serving.duckdb")
    rules = load_rules(rules_path)
    checkpoint_path = tmp_path / "checkpoint.json"

    assert consume_until(broker, store, checkpoint_path, rules, topics, DEMO_COUNT) == DEMO_COUNT
    assert Checkpoint(checkpoint_path).offset == DEMO_COUNT
    assert store.claims_on("2024-08-01") == 1
    assert store.approval_rate() == {"rate": 0.5, "decisions": 2.0}
    utilization = {row[0]: row[-1] for row in store.utilization()}
    assert utilization == {"BY001": 0.6}
    assert store.con.execute("SELECT COUNT(*) FROM error_reject").fetchone() == (1,)

    dead = read_all(broker, dlq, 1)
    assert len(dead) == 1
    assert dead[0][1]["event"]["event_id"] == "E4"

    # A restarted consumer with a new connection resumes from the saved offset: it handles only
    # the event published after the first run, and nothing before it is applied again.
    broker.publish(
        topic, {"event_id": "E8", "type": "claim_notification", "claim_id": "CLM901", "notified_on": "2024-08-01"}
    )
    restarted = broker_from_env()
    assert consume_until(restarted, store, checkpoint_path, rules, topics, 1) == 1
    assert Checkpoint(checkpoint_path).offset == DEMO_COUNT + 1
    assert store.claims_on("2024-08-01") == 2
    assert store.approval_rate() == {"rate": 0.5, "decisions": 2.0}
    assert store.con.execute("SELECT COUNT(*) FROM error_reject").fetchone() == (1,)
    store.close()


def test_kafka_offsets_come_from_the_broker(kafka_env: None, topics: tuple[str, str]) -> None:
    topic, _ = topics
    broker = broker_from_env()
    publish_demo(broker, topic)
    events = read_all(broker, topic, DEMO_COUNT)
    assert [offset for offset, _ in events] == list(range(DEMO_COUNT))
    assert [event["event_id"] for _, event in events] == [event["event_id"] for event in demo_events()]
    tail: list = []
    deadline = time.monotonic() + 30
    while not tail and time.monotonic() < deadline:
        tail = broker.read_from(topic, 5)
    assert [offset for offset, _ in tail] == [5, 6]


def test_postgres_serving_store_upserts_and_survives_a_full_replay(
    kafka_env: None,
    dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rules_path: Path,
    topics: tuple[str, str],
) -> None:
    topic, _ = topics
    monkeypatch.setenv("SERVING_DSN", dsn)
    broker = broker_from_env()
    publish_demo(broker, topic)
    rules = load_rules(rules_path)
    store = _open_store(tmp_path / "unused.duckdb")
    assert type(store).__name__ == "PostgresServing"
    assert not (tmp_path / "unused.duckdb").exists()

    def counts() -> dict[str, int]:
        tables = ["serve_decision", "serve_exposure", "serve_claim", "serve_premium", "serve_buyer_grade"]
        tables.append("error_reject")
        with store.con.cursor() as cur:
            result = {}
            for table in tables:
                cur.execute(f"SELECT COUNT(*) FROM {table}")
                result[table] = cur.fetchone()[0]
        return result

    try:
        assert consume_until(broker, store, tmp_path / "first.json", rules, topics, DEMO_COUNT) == DEMO_COUNT
        expected = {
            "serve_decision": 2,
            "serve_exposure": 1,
            "serve_claim": 1,
            "serve_premium": 1,
            "serve_buyer_grade": 1,
            "error_reject": 1,
        }
        assert counts() == expected
        with store.con.cursor() as cur:
            cur.execute("SELECT approved FROM serve_decision ORDER BY decision_id")
            assert [row[0] for row in cur.fetchall()] == [True, False]
            cur.execute("SELECT utilized_amount / approved_limit FROM serve_exposure WHERE buyer_id = 'BY001'")
            assert cur.fetchone()[0] == pytest.approx(0.6)
            cur.execute("SELECT rule_id, record_key FROM error_reject")
            assert cur.fetchone()[1] == "E4"

        # A lost checkpoint replays the whole topic. Upserts and the reject replace must not double rows.
        replayed = consume_until(broker, store, tmp_path / "lost.json", rules, topics, DEMO_COUNT)
        assert replayed == DEMO_COUNT
        assert counts() == expected
    finally:
        with store.con.cursor() as cur:
            for table in ["serve_decision", "serve_exposure", "serve_claim", "serve_premium", "serve_buyer_grade"]:
                cur.execute(f"DROP TABLE IF EXISTS {table}")
            cur.execute("DROP TABLE IF EXISTS error_reject")
        store.con.commit()
        store.close()
