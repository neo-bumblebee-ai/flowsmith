---
id: operate_and_correct
title: Restartable batches, feedback files, and corrections
skills:
  - python-pipeline
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/corrections.csv')
---

# Operate the batch

Add batch control, corrections, and `warehouse/pipeline.py`. Wire the earlier modules into one run.

## Restartability

- `batch_control` records batch id, source, step, watermark, and status.
- Steps: stage, dimensions, facts, snapshots, late resolve, quality, feedback.
- A simulated failure at `facts` marks that step failed. The next `run_batch` with the same id skips succeeded steps and does not duplicate premium rows.

## Bad rows, feedback, corrections

- `premiums_bad.csv` is a new file, not subject to the incremental watermark. `strict_fk` is true.
- PRM007 loads. PRM005 (unknown policy) and PRM006 (negative amount) are quarantined with rule id, reason, batch id, and record key.
- Good rows continue. Notifiers: a real JSON and CSV file in the outbox, plus email and webhook stubs that record the payload and do not send.
- `corrections.csv` references the original record keys. Re-validate, load the fixed premiums, mark the rejects resolved with `resolution_batch_id`, and append `correction_audit`.
- After the late policy file is applied, PRM008 is in `fact_premium` exactly once.

## Interface contract

Depends on every earlier warehouse module. Those files are already in the workspace, including `warehouse/sqlutil.py`. Do not rewrite them. This spec adds the three modules below.

### warehouse/batch.py

- `step_row(con, batch_id: str, step: str) -> tuple | None` — `(status, started_at, finished_at, watermark)` from `batch_control`, or None.
- `run_steps(con, *, batch_id: str, source: str, steps: list[str], handlers: dict, watermark: str | None = None, fail_step: str | None = None) -> list[str]` — run steps that are not already `succeeded`. `fail_step` raises `RuntimeError` whose message contains `simulated failure at` and that step name, and marks the step `failed`. A later call skips `succeeded` steps and keeps their `finished_at`.

### warehouse/corrections.py

- `apply_corrections(con, correction_file: Path, resolution_batch_id: str) -> dict[str, int]` — keys `loaded` and `still_invalid`. Match `record_key` to an open reject, re-validate, upsert `fact_premium` when the policy exists and amounts are non-negative, call `mark_resolved`, and append `correction_audit` with columns `record_key`, `original_batch_id`, `resolution_batch_id`, `outcome`, `detail`. `outcome` is `loaded` or `still_invalid`.

### warehouse/pipeline.py

- `run_batch(db_path: Path, data_dir: Path, batch_id: str, *, rules_path: Path, outbox: Path, strict_fk: bool = False, rebuild_dims: bool = True, incoming_premiums: Path | None = None, append_policies: Path | None = None, correction_file: Path | None = None, fail_step: str | None = None, as_of: str = "2024-12-31", steps: list[str] | None = None, notifiers: list | None = None) -> dict` — keys include `batch_id`, `steps_ran`, `premium_rows`, `open_premium_rejects`, `file_paths`, `email_messages`, `webhook_messages`.
- Default steps are `stage`, `dimensions`, `facts`, `snapshots`, `late_resolve`, `quality`, `feedback`. `incoming_premiums` is staged as `stg_incoming_premium` and is not filtered by the watermark. `append_policies` appends to `stg_policies` and does not replace the other staging tables.
- Default notifiers are a file writer plus `EmailNotifier` and `WebhookNotifier` from `warehouse.quarantine` (already created). `EmailNotifier.notify` returns `email-stub:not-sent`. `WebhookNotifier.notify` returns `webhook-stub:not-sent`. Neither opens a socket. The file notifier writes `outbox/<source>/<batch_id>.json` and a sibling CSV with columns `record_key`, `rule_id`, `reason`. `Reject` fields are `record_key`, `rule_id`, `reason`, `source`, `batch_id`. `Notification` fields are `batch_id`, `source`, `rejects`.
