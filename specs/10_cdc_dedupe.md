---
id: cdc_dedupe
title: Apply a CDC feed with duplicates, out-of-order events, and deletes
skills:
  - sql-quality
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/claim_cdc_1.csv')
---

# Change data capture

A claims system sends change events. Events can repeat, arrive late, and delete records. Maintain a current-state table that is correct and safe to replay.

## Rules

- An event has `event_id`, `claim_id`, `op` (`c` create, `u` update, `d` delete), `seq` (an integer that increases per claim), `status`, `amount`, and `event_at`.
- An `event_id` that was already processed, or that appears earlier in the same batch, is a `duplicate`. Ignore it. Never count it as applied.
- Within a batch, process each claim's events in `seq` order, whatever order they arrive in.
- An event whose `seq` is not above the claim's `last_seq` is `stale`. Ignore it. Equal `seq` is stale.
- A delete (`d`) sets `is_deleted` to true, records its `seq`, and keeps the last `status` and `amount`. Count it as `deleted`, not `applied`. A delete for an unknown claim inserts a deleted row with null `status` and `amount`.
- A create or update with a higher `seq` than a deleted claim reinstates it: `is_deleted` is false and `status` and `amount` come from the event.
- Every event that is not a duplicate is logged once in `batch_cdc_event`, including stale ones.
- Replaying a batch changes nothing: `applied` and `deleted` are zero.

## Interface contract

Depends on `warehouse.sqlutil.ident`. That file is already in the workspace. Do not rewrite it. This spec adds one module.

### warehouse/cdc.py

- `apply_cdc(con, batch_id: str, *, source_table: str = "stg_claim_cdc", target: str = "fact_claim_current") -> dict[str, int]` — apply the events in `source_table` to `target`. Return a dict with exactly the keys `applied`, `duplicates`, `stale`, `deleted`. Create `target` and `batch_cdc_event` if they do not exist.

Tables and columns:

- `stg_claim_cdc` columns: `event_id`, `claim_id`, `op`, `seq`, `status`, `amount`, `event_at`. Values may be varchar in staging. Cast `seq` to an integer and `amount` to a decimal. A blank `amount` is null.
- `fact_claim_current` columns: `claim_id` (primary key), `status`, `amount`, `last_seq`, `is_deleted`, `batch_id`.
- `batch_cdc_event` columns: `event_id` (primary key), `batch_id`.
- Sample feeds: `data/claim_cdc_1.csv` then `data/claim_cdc_2.csv`. The first batch returns `applied` 4, `duplicates` 1, `stale` 0, `deleted` 1. The second returns `applied` 2, `duplicates` 1, `stale` 1, `deleted` 0.
