---
id: facts_and_late_arrivals
title: Premium and claim facts, watermarks, and late policies
skills:
  - sql-quality
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/premiums.csv')
---

# Transaction facts

Add quarantine, watermark, and fact modules.

## Facts

- `fact_premium` grain is `premium_id`. Store policy, policyholder, product, and broker attributes from the SCD2 version effective on `posted_at`.
- PRM001 (2024-02-15) uses policyholder country US and broker BR001. PRM002 (2024-07-15) uses GB and BR002.
- `fact_claim` grain is `claim_txn_id`.

## Watermark and late arrivals

- `WATERMARK_OP` is exclusive (`>`). A posted_at equal to the watermark is not loaded again.
- PRM008 references POL004, which is not in the first policy extract. Park it in `late_arriving`.
- After `policies_late.csv` is appended and dimensions are rebuilt, resolve PRM008 once. A second resolve does not insert another row.
- Negative amounts are quarantined. Unknown policies are quarantined only when `strict_fk` is true; otherwise they are late.

## Interface contract

Depends on staging and dimensions. `warehouse/sqlutil.py`, `warehouse/staging.py`, and `warehouse/dims.py` are already in the workspace. Do not rewrite them. This spec adds the three modules below.

### warehouse/quarantine.py

- `Reject` — fields `record_key`, `rule_id`, `reason`, `source`, `batch_id`, optional `payload`.
- `Notification` — fields `batch_id`, `source`, `rejects`.
- `quarantine(con, reject: Reject) -> None` — insert an open row in `error_reject`, replacing any open row for the same record key and source.
- `open_rejects(con, *, batch_id: str | None = None, source: str | None = None) -> list[Reject]`.
- `mark_resolved(con, record_key: str, resolution_batch_id: str) -> None` — set `status` to `resolved` and store `resolution_batch_id`.
- `error_reject` columns: `batch_id`, `source`, `rule_id`, `reason`, `record_key`, `payload`, `status`, `resolution_batch_id`.

### warehouse/incremental.py

- `WATERMARK_OP` — the constant `">"`. An equal timestamp is not after the watermark.
- `is_after_watermark(value: str, watermark: str | None) -> bool` — true when `watermark` is None. When `watermark` is set, true only when `value` is strictly later (`WATERMARK_OP`). An equal timestamp returns false.
- `advance_watermark(con, source: str, candidate: str | None, batch_id: str) -> str | None` — move `load_watermark.watermark` forward only. Never move it backward.
- `park_late(con, *, record_key: str, source: str, payload: dict, reason: str, batch_id: str) -> None` — one open row in `late_arriving`.
- `resolve_late_premiums(con, batch_id: str) -> int` — load parked premiums whose policy version now exists, mark those rows `resolved`, and return how many were resolved. A second call returns zero.
- `late_arriving` columns: `record_key`, `source`, `payload`, `reason`, `batch_id`, `status`.

### warehouse/facts.py

- `load_premiums(con, batch_id: str, *, source_table: str = "stg_premiums", strict_fk: bool = False, watermark: str | None = None) -> dict` — keys `loaded`, `rejected`, `late`, `max_posted_at`. Upsert `fact_premium` by `premium_id`. Columns include `premium_id`, `policy_id`, `policy_sk`, `policyholder_sk`, `policyholder_country`, `product_code`, `broker_id`, `currency_code`, `posted_at`, `date_key`, `written_amount`, `earned_amount`, `batch_id`. Country and broker come from the SCD2 version effective on `posted_at`.
- `load_claims(con, batch_id: str) -> int` — upsert `fact_claim` by `claim_txn_id`. Columns include `claim_txn_id`, `claim_id`, `policy_id`, `policy_sk`, `txn_type`, `amount`, `txn_at`, `date_key`, `batch_id`. `txn_type` is one of `reported`, `paid`, `reserve`, `closed`.
- Unknown policy with `strict_fk` false parks a `late_arriving` row with `status` `open`. Negative written or earned amounts call `quarantine` with rule id `premium_amount_non_negative`.
- Source names: a rejected premium uses `source` `premiums` and a rejected claim uses `claims`. A parked late premium uses `premium`.
