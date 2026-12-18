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
