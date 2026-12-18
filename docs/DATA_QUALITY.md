# Data quality

Northwind Assurance treats data quality as a layer, not a comment in a loader. Rules live in `examples/northwind/dq/rules.yaml`. `warehouse/quality.py` evaluates them. The stream consumer calls `validate_row` on the same event rules.

## Rule types

| Type | Use |
| --- | --- |
| `not_null` | A column must be present |
| grain | The listed columns are unique. Severity is block |
| `foreign_key` | A column exists in the referenced table. Skipped when that table is absent |
| `range` | Numeric min and/or max |
| `allowed_values` | A closed set, such as decision type or claim transaction type |
| `compare` | `left` versus `right`, with an optional `unless` column |
| `freshness` | A timestamp must fall within `max_age_days` of the demo as-of date `2024-12-31` |
| `scd2_overlap` | Half-open effective ranges for one business key must not overlap |

`block` fails the quality step. `warn` is stored and does not fail the batch. Results are written to `dq_result` with the batch id, rule id, severity, pass flag, and failure count.

The exposure rule is the credit-limit check: utilized amount must be less than or equal to the approved limit unless `over_limit_flag` is true. A flagged breach is a warn (`exposure_over_limit_flagged`). An unflagged breach is a block and, in the loader, a quarantined row that never reaches the fact.

Loss ratio under zero is a block. Loss ratio above 1.5 is a warn. The synthetic book stays under that warn threshold; a test injects the failures the happy path does not produce.

## Quarantine

`error_reject` stores `batch_id`, `source`, `rule_id`, `reason`, `record_key`, the payload, `status` (`open` or `resolved`), and `resolution_batch_id`.

Loaders keep good rows when the bad ones are row-level. `premiums_bad.csv` is the demo: PRM007 loads, PRM005 fails the policy foreign key, and PRM006 fails the non-negative amount rule.

## Feedback

`FileNotifier` writes `outbox/<source>/<batch_id>.json` and a CSV with the record key, rule id, and reason. `EmailNotifier` and `WebhookNotifier` implement the same interface, store the message, and return `email-stub:not-sent` or `webhook-stub:not-sent`. They do not open a socket. A test replaces `socket.socket` and calls them.

## Corrections

`corrections.csv` names the original record key and batch. The pipeline re-validates the replacement, loads it when the policy exists and the amounts are non-negative, marks the open reject resolved, and appends `correction_audit`. A still-invalid correction stays open and is audited as `still_invalid`.

## Restartability

`batch_control` has one row per step: batch id, source, step, watermark, status, start, finish. A failed step is retried. A succeeded step is skipped. Fact writes delete the business key and insert, so a replay does not double the row. The watermark moves forward only, and it is exclusive: a `posted_at` equal to the watermark is already loaded.

Late policies are not rejects. PRM008 waits in `late_arriving` until POL004 is staged, then loads once.

## Streaming

The consumer uses the `events` section of the same YAML file. A failing event is published to `northwind.dlq` and inserted into `error_reject`. Accepted events are upserts. The checkpoint stores the offset and the event ids, so a restart does not apply an event twice.
