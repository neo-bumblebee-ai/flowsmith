---
id: schema_drift
title: Detect and handle schema drift in an extract
skills:
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/premiums_drift_added.csv')
---

# Schema drift

Source extracts change shape without warning. Detect the change, decide whether the load is safe, and record what happened.

## Rules

- Drift has four kinds: `added` columns (in the file, not expected), `missing` columns (expected, not in the file), `reordered` (the shared columns appear in a different order than expected), and `bad_types` (values that cannot be cast to the expected type).
- Blank values are not type errors. Count a type error only for a non-empty value that fails `TRY_CAST`.
- Decision `block`: a required column is missing, or any value fails its type. Decision `warn`: columns were added, or an optional column is missing. Decision `accept`: no drift, or reordering only. Check block first.
- A load keeps only the expected columns, in the expected order, cast to the expected types. Added columns are dropped. A missing optional column loads as NULL.
- Every load attempt writes one row to `dq_schema_drift`, including a blocked one.
- A blocked load raises `SchemaBlocked` and leaves the destination table untouched.

## Interface contract

Depends on `warehouse.sqlutil.ident`. That file is already in the workspace. Do not rewrite it. This spec adds one module.

### warehouse/schema_drift.py

- `SchemaBlocked` — a `ValueError` subclass.
- `DriftReport` — a dataclass with fields `added: list[str]`, `missing: list[str]`, `reordered: bool`, `bad_types: dict[str, int]` mapping a column to its count of bad values. `added` and `missing` are sorted.
- `detect_drift(con, csv_path: Path, expected: dict[str, str]) -> DriftReport` — `expected` maps column name to a DuckDB type such as `DATE` or `DECIMAL(18,2)`.
- `decide(report: DriftReport, *, required: set[str]) -> str` — return `block`, `warn`, or `accept`.
- `load_with_drift(con, table: str, csv_path: Path, expected: dict[str, str], *, required: set[str], batch_id: str) -> dict` — return a dict with keys `decision` and `rows`.
- `dq_schema_drift` columns: `batch_id`, `table_name`, `decision`, `added`, `missing`, `reordered`. `added` and `missing` hold comma-joined column names, or an empty string.

Sample extracts in `data/`: `premiums_drift_added.csv` (adds `channel`), `premiums_drift_reordered.csv`, `premiums_drift_missing_optional.csv` (no `earned_amount`), `premiums_drift_missing_required.csv` (no `written_amount`), `premiums_drift_types.csv` (one `written_amount` of `12O00`). The expected premium schema is `premium_id` VARCHAR, `policy_id` VARCHAR, `posted_at` DATE, `written_amount` DECIMAL(18,2), `earned_amount` DECIMAL(18,2), `currency_code` VARCHAR. The required columns are `premium_id`, `policy_id`, `posted_at`, and `written_amount`.
