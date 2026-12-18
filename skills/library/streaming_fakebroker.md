---
name: streaming_fakebroker
applies_to:
  - streaming_serving
  - publish_demo
  - FakeBroker
---

# FakeBroker and publish_demo

`test_streaming.py` does `broker = FakeBroker()` and `assert publish_demo(broker) == 7`. The return value is the number of events published, not a hardcoded subset.

`demo_events()` is the full demo list: seven events, ids E1 through E7 (two credit decisions, two exposures, one claim, one premium, one risk-grade change). One exposure is over the limit.

```python
def publish_demo(broker: Broker, topic: str = EVENTS_TOPIC) -> int:
    events = demo_events()
    for event in events:
        broker.publish(topic, event)
    return len(events)
```

`consume_available` then returns 7 the first time. The over-limit event goes to the dead-letter topic and `error_reject`. A second consume from the same checkpoint returns 0 and must not change the counts.

Don't do this: publish three events and `return 3`. Count `len(demo_events())` after publishing every item in that list.
