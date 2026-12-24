"""Optional Redpanda/Kafka broker. Imported only when BROKER=kafka."""

from __future__ import annotations

import json
from typing import Any


class KafkaBroker:
    """Publish and read JSON events. Offsets come from the broker, not a list index.

    The checkpoint holds the offset, so reads assign partition 0 directly. Joining a consumer
    group would make a new reader wait for the last one's session to time out.
    """

    def __init__(self, bootstrap: str) -> None:
        try:
            from confluent_kafka import Consumer, Producer, TopicPartition
        except ImportError as exc:
            raise RuntimeError(
                "confluent-kafka is not installed. Install the stream extra: uv sync --extra stream"
            ) from exc
        self._producer = Producer({"bootstrap.servers": bootstrap})
        self._consumer = Consumer(
            {
                "bootstrap.servers": bootstrap,
                "group.id": "northwind-serving",
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
            }
        )
        self._partition = TopicPartition
        self._bootstrap = bootstrap

    def publish(self, topic: str, event: dict[str, Any]) -> int:
        self._producer.produce(topic, json.dumps(event).encode("utf-8"))
        self._producer.flush(10)
        return 0

    def read_from(self, topic: str, offset: int) -> list[tuple[int, dict[str, Any]]]:
        self._consumer.assign([self._partition(topic, 0, offset)])
        found: list[tuple[int, dict[str, Any]]] = []
        while True:
            message = self._consumer.poll(1.0)
            if message is None:
                break
            if message.error():
                break
            if message.offset() < offset:
                continue
            found.append((int(message.offset()), json.loads(message.value().decode("utf-8"))))
            if len(found) >= 100:
                break
        return found
