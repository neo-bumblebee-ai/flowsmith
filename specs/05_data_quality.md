---
id: data_quality
title: Declarative data-quality rules
skills:
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/claims.csv')
---

# Data quality as a layer

Add `dq/rules.yaml` and `warehouse/quality.py`.

## Rules

Declare, per table where it applies:

- not null, grain / uniqueness, foreign keys, ranges, allowed values
- cross-field compare: utilized exposure must be within the approved limit unless `over_limit_flag` is set (block). A flagged over-limit row is a warn.
- freshness against the demo as-of date `2024-12-31`
- SCD2 overlap on policyholder, buyer, policy, and credit limit (block)
- loss ratio below zero is a block; loss ratio above 1.5 is a warn

## Rule keys

Every rule has `id`, `type`, and `severity` (`block` or `warn`), plus:

- `not_null`: `column`. In `validate_row`, a missing value and an empty string both fail.
- `range`: `column`, with `min`, `max`, or both. A value equal to a bound passes. A missing or empty value is skipped.
- `allowed_values`: `column` and `values`.
- `foreign_key`: `column`, `ref_table`, `ref_column`. The failure count is the rows whose value is not null and has no match.
- `compare`: `left`, `op` (one of `<=`, `<`, `>=`, `>`, `=`), `right`, and an optional `unless` column.
- `freshness`: `column` and `max_age_days`, measured back from `as_of`. The `as_of` argument wins over the `as_of` key in the rules, which wins over `2024-12-31`.

## Results

- `run_rules` returns one record per rule with severity, pass/fail, and failure count.
- `write_dq_results` stores them in `dq_result` for the batch.
- `blocking_failures` ignores warns.
- `validate_row` applies the event rules so the stream uses the same definitions.
- A clean warehouse load has no blocking failures. An injected overlap and an unflagged over-limit row fail closed.

## Interface contract

Earlier warehouse modules, including `warehouse/sqlutil.py`, are already in the workspace. Do not rewrite them. This spec adds `dq/rules.yaml` and `warehouse/quality.py`. The YAML file is data, not a Python module. Rule ids the runner must emit include `exposure_within_limit`, `exposure_over_limit_flagged`, and `policyholder_no_overlap`.

### warehouse/quality.py

- `load_rules(path: Path) -> dict` — parse the YAML file. Event rules live under `events`, keyed by event type such as `exposure`.
- `run_rules(con, rules: dict, *, as_of: str | None = None) -> list[dict]` — one record per rule that can run. Each record has `rule_id`, `table_name`, `severity`, `passed`, `failure_count`, and `detail`. Skip a table that is not in the database. Skip a foreign key whose reference table is absent.
- `blocking_failures(results: list[dict]) -> list[dict]` — records with `severity` `block` and `passed` false. Warnings stay out of this list.
- `write_dq_results(con, results: list[dict], batch_id: str) -> None` — replace `dq_result` rows for `batch_id`. Columns: `batch_id`, `rule_id`, `table_name`, `severity`, `passed`, `failure_count`, `detail`.
- `validate_row(row: dict, rules: list[dict]) -> list[tuple[str, str]]` — row-level failures as `(rule_id, reason)`. A compare rule with `unless` passes when that field is true.
- `event_rules(rules: dict, event_type: str) -> list[dict]` — the `rules` list for that event type, or an empty list.

`run_rules` understands rule types `not_null`, `range`, `allowed_values`, `foreign_key`, `compare`, `freshness`, and `scd2_overlap`, plus a table `grain` list that is a block rule.
