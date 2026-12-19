---
id: scd2_merge
title: Incremental SCD2 merge from a change feed
skills:
  - sql-quality
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/policyholder_changes.csv')
---

# Merge a change feed into an SCD2 dimension

The dimension layer already builds SCD2 tables from a full history. This spec adds an incremental path: apply a feed of changes to an existing SCD2 table without rebuilding it.

## Rules

- Apply changes in `updated_at` order. Changes with the same `updated_at` apply in file order.
- An `upsert` whose attributes equal the current version is `unchanged`.
- An `upsert` newer than the current version's `effective_from` closes the current version (`effective_to` is the change's `updated_at`, `is_current` becomes false) and inserts a new current version. Count one `closed` and one `inserted`.
- An `upsert` for a key with no current version inserts a current version, unless the key's latest `effective_to` is later than the change. Then it is `stale`.
- A change older than the current version's `effective_from` is `stale`. A change at exactly `effective_from` with different attributes is also `stale`. Stale changes write nothing.
- A `delete` closes the current version at `updated_at` and adds no row. A delete for a key with no current version is `unchanged`. A delete at or before the current `effective_from` is `stale`.
- The `op` column is optional. When the changes table has no `op` column, every row is an `upsert`.
- New surrogate keys continue from the largest existing value.
- Running the same feed twice inserts and closes nothing the second time. Versions never overlap, and a key has at most one current version.

## Interface contract

Depends on `warehouse.sqlutil.ident` and `warehouse.dims.build_scd2`. Those files are already in the workspace. Do not rewrite them. This spec adds one module.

### warehouse/scd2_merge.py

- `merge_scd2(con, *, dest: str, key: str, attrs: list[str], sk: str, changes: str, when: str = "updated_at") -> dict[str, int]` — merge the table named `changes` into the SCD2 table named `dest`. Return a dict with exactly the keys `inserted`, `closed`, `unchanged`, `stale`.

Tables and columns the module reads and writes:

- The table named by `dest` has the surrogate key column named by `sk`, the business key named by `key`, the columns in `attrs`, `effective_from`, `effective_to`, and `is_current`.
- The table named by `changes` has the business key, the columns in `attrs`, the `when` column, and optionally `op` with values `upsert` or `delete`.
- Sample feed: `data/policyholder_changes.csv`, applied to `dim_policyholder` built from `data/policyholders.csv`. One run returns `inserted` 3, `closed` 3, `unchanged` 1, `stale` 1.
