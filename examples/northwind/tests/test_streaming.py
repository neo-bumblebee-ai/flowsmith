from __future__ import annotations

from pathlib import Path

from warehouse.quality import load_rules
from warehouse.streaming import (
    Checkpoint,
    FakeBroker,
    ServingStore,
    consume_available,
    publish_demo,
)


def test_stream_quarantine_aggregates_and_restart(tmp_path: Path, rules_path: Path) -> None:
    broker = FakeBroker()
    assert publish_demo(broker) == 7
    store = ServingStore(tmp_path / "serving.duckdb")
    checkpoint = Checkpoint(tmp_path / "checkpoint.json")
    rules = load_rules(rules_path)
    handled = consume_available(broker, store, checkpoint, rules)
    assert handled == 7
    assert store.claims_on("2024-08-01") == 1
    rate = store.approval_rate()
    assert rate["decisions"] == 2
    assert rate["rate"] == 0.5
    utilization = {row[0]: row[-1] for row in store.utilization()}
    assert utilization["BY001"] == 0.6
    assert "BY009" not in utilization
    assert store.over_limit_alerts() == []
    dead = broker.read_from("northwind.dlq", 0)
    assert len(dead) == 1
    errors = store.con.execute("SELECT COUNT(*) FROM error_reject").fetchone()
    assert errors == (1,)

    again = consume_available(broker, store, Checkpoint(tmp_path / "checkpoint.json"), rules)
    assert again == 0
    assert store.claims_on("2024-08-01") == 1
    errors_again = store.con.execute("SELECT COUNT(*) FROM error_reject").fetchone()
    assert errors_again == (1,)
    grade = store.con.execute("SELECT risk_grade FROM serve_buyer_grade WHERE buyer_id = 'BY001'").fetchone()
    assert grade == ("BBB",)
    store.close()


SPEC_EVENTS = [
    {
        "event_id": "E1",
        "type": "credit_decision",
        "decision_id": "CD100",
        "buyer_id": "BY001",
        "country_code": "GB",
        "industry": "timber",
        "decision_type": "increase",
        "requested_amount": 180000,
        "approved_amount": 150000,
    },
    {
        "event_id": "E2",
        "type": "credit_decision",
        "decision_id": "CD101",
        "buyer_id": "BY004",
        "country_code": "US",
        "industry": "agriculture",
        "decision_type": "cancel",
        "requested_amount": 20000,
        "approved_amount": 0,
    },
    {
        "event_id": "E3",
        "type": "exposure",
        "buyer_id": "BY001",
        "country_code": "GB",
        "industry": "timber",
        "approved_limit": 150000,
        "utilized_amount": 90000,
        "over_limit_flag": False,
    },
    {
        "event_id": "E4",
        "type": "exposure",
        "buyer_id": "BY009",
        "country_code": "FR",
        "industry": "ceramics",
        "approved_limit": 100,
        "utilized_amount": 500,
        "over_limit_flag": False,
    },
    {"event_id": "E5", "type": "claim_notification", "claim_id": "CLM900", "notified_on": "2024-08-01"},
    {
        "event_id": "E6",
        "type": "premium_posting",
        "premium_id": "PRM900",
        "policy_id": "POL001",
        "written_amount": 1000,
    },
    {"event_id": "E7", "type": "risk_grade_change", "buyer_id": "BY001", "risk_grade": "BBB"},
]


def test_demo_publishes_the_seven_spec_events_in_order() -> None:
    broker = FakeBroker()
    assert publish_demo(broker, topic="demo") == 7
    published = [event for _, event in broker.read_from("demo", 0)]
    assert [sorted(event) for event in published] == [sorted(event) for event in SPEC_EVENTS]
    # The spec fixes the keys and the values, not their Python types: compare numbers as numbers, the rest as text.
    for event, expected in zip(published, SPEC_EVENTS, strict=True):
        for key, want in expected.items():
            got = event[key]
            if isinstance(want, (int, float)) and not isinstance(want, bool):
                assert float(got) == want, (expected["event_id"], key)
            else:
                assert str(got).lower() == str(want).lower(), (expected["event_id"], key)


def _consume(tmp_path: Path, rules_path: Path, events: list[dict]) -> ServingStore:
    broker = FakeBroker()
    for event in events:
        broker.publish("northwind.events", event)
    store = ServingStore(tmp_path / "serving.duckdb")
    consume_available(broker, store, Checkpoint(tmp_path / "checkpoint.json"), load_rules(rules_path))
    return store


def _decision(event_id: str, decision_type: str, approved_amount: float) -> dict:
    return {
        "event_id": event_id,
        "type": "credit_decision",
        "decision_id": f"CD-{event_id}",
        "buyer_id": f"BY-{event_id}",
        "country_code": "GB",
        "industry": "timber",
        "decision_type": decision_type,
        "requested_amount": 50000,
        "approved_amount": approved_amount,
    }


def test_approval_needs_a_non_cancel_type_and_an_amount_above_zero(tmp_path: Path, rules_path: Path) -> None:
    store = _consume(
        tmp_path,
        rules_path,
        [
            _decision("A1", "new", 40000),  # approved
            _decision("A2", "new", 0),  # zero amount: not approved
            _decision("A3", "cancel", 40000),  # cancel: not approved, whatever the amount
            _decision("A4", "reduce", 10000),  # approved
        ],
    )
    rate = store.approval_rate()
    assert rate["decisions"] == 4
    assert rate["rate"] == 0.5
    store.close()


def _exposure(event_id: str, buyer_id: str, limit: float, utilized: float, flag: bool) -> dict:
    return {
        "event_id": event_id,
        "type": "exposure",
        "buyer_id": buyer_id,
        "country_code": "GB",
        "industry": "timber",
        "approved_limit": limit,
        "utilized_amount": utilized,
        "over_limit_flag": flag,
    }


def test_over_limit_alerts_list_only_rows_above_the_limit(tmp_path: Path, rules_path: Path) -> None:
    store = _consume(
        tmp_path,
        rules_path,
        [
            _exposure("X1", "BY101", 1000, 1000, False),  # at the limit: stored, not above it
            _exposure("X2", "BY102", 1000, 1500, True),  # flagged over limit: stored and alerted
            _exposure("X3", "BY103", 1000, 1500, False),  # unflagged over limit: dead letter
        ],
    )
    assert store.over_limit_alerts() == [("BY102", 1000, 1500)]
    utilization = {row[0]: row[-1] for row in store.utilization()}
    assert utilization == {"BY101": 1.0, "BY102": 1.5}
    errors = store.con.execute("SELECT batch_id, COUNT(*) FROM error_reject GROUP BY batch_id").fetchall()
    assert errors == [("stream", 1)]
    store.close()
