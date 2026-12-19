---
id: daily_load
title: One automated daily load across batch, SCD2 merge, CDC, and drift-gated premiums
skills:
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/policyholder_changes.csv')
---

# Daily load

The warehouse already has a restartable core batch, an SCD2 merge, a CDC apply, and a schema-drift gate. Each runs on its own. Join them into one load that a scheduler can call every day with no human in the loop.

## Rules

- Run the core batch first. On the first run (no `dim_policyholder` yet) it builds the dimensions from full extracts. On later runs it must not rebuild them, so history added by the merge is kept.
- Then read new files from an inbox folder, in this order:
  1. `policyholder_changes*.csv`: stage, then merge into `dim_policyholder` (key `policyholder_id`, attributes `name` and `country_code`, surrogate key `policyholder_sk`).
  2. `claim_cdc*.csv`, in file-name order: stage as varchar, then apply to `fact_claim_current`.
  3. `premiums*.csv`, in file-name order: pass each through the schema-drift gate. A file that is accepted or warned is loaded through an incremental premium batch with its own batch id (`<batch_id>-premiums-<n>`, counting from 1). A blocked file is skipped and the run carries on.
- After a file is handled, move it to `processed/<batch_id>` under the inbox. Move a blocked file to `rejected/<batch_id>`. A second run with an empty inbox reads nothing.
- Running the same files again on a later day changes nothing: the merge reports zero inserted and closed, and CDC reports zero applied and deleted.
- Premium IDs stay unique in `fact_premium`.

## Interface contract

Depends on `warehouse.pipeline.run_batch`, `warehouse.scd2_merge.merge_scd2`, `warehouse.cdc.apply_cdc`, `warehouse.schema_drift.load_with_drift` and `SchemaBlocked`, and `warehouse.sqlutil`. Those files are already in the workspace. Do not rewrite them. This spec adds one module.

### warehouse/daily.py

- `run_daily(db_path: Path, data_dir: Path, batch_id: str, *, rules_path: Path, outbox: Path, inbox: Path, notifiers: list | None = None) -> dict` — run the core batch, then apply the inbox. Return a dict with the keys `batch_id`, `core_premium_rows`, `policyholder_changes`, `claim_cdc`, and `premiums`.
- `main(argv: list[str] | None = None) -> int` — command line: `--db`, `--inbox`, `--batch-id`, `--data-dir`, `--rules`, and `--demo`, which builds a fresh warehouse and a sample inbox in a temporary folder.

Report shape:

- The value under `policyholder_changes` is a list with one dict per file: `file` plus the merge counts.
- The value under `claim_cdc` is a list with one dict per file: `file` plus the CDC counts.
- The value under `premiums` is a list with one dict per file: `file` and `decision` (`accept`, `warn`, or `block`), plus `premium_rows` when loaded or `reason` when blocked.

Tables:

- `stg_policyholder_changes`, `stg_claim_cdc`, and `stg_incoming_premium_checked` are the staging tables for the three inbox steps.
- Sample inbox: `data/policyholder_changes.csv`, `data/claim_cdc_1.csv`, `data/claim_cdc_2.csv`, `data/premiums_drift_added.csv`, `data/premiums_drift_types.csv`. The first run returns 4 core premium rows, a merge of 3 inserted, 3 closed, 1 unchanged, 1 stale, CDC counts that match the CDC spec for each file, a `warn` for the added-column file, and a `block` for the mistyped file.
