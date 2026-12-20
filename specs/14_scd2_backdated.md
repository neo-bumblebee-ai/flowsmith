---
id: scd2_backdated
title: Apply backdated changes to SCD2 history and re-point the facts
skills:
  - sql-quality
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/policyholder_backdated.csv')
---

# Backdated changes

Sometimes the business learns late that something changed months ago. The dimension history has to be rewritten in the middle, not only at the end, and the facts that pointed at the old version have to follow.

## What a change means

A change has a business key, attribute values, and a time. It says: from this time on, the key had these values, until the next version that already exists.

A version covers the time from `effective_from` up to, but not including, `effective_to`. A version with no `effective_to` is open. `is_current` is true for an open version and false for every other one. Keep that true after every step. A key has at most one open version. It can have none: a key whose last version has an `effective_to` is closed, and none of its versions is current. That is a valid state, not an error.

## Applying one change

Look at the versions of the key and take the first case that fits.

1. A version starts at exactly the change time. If its values equal the change, count `unchanged`. Otherwise overwrite the values on that row, keep its surrogate key, and count `corrected`.
2. The change time falls inside a version, after its start. If the values equal that version, count `unchanged`. Otherwise split it: the old row now ends at the change time, and a new row runs from the change time to the old row's former end. Count `inserted`.
3. No version covers the change time. Insert a row that runs from the change time to the start of the next later version of that key, or an open row when there is none. Count `inserted`. This covers a new key, a time before the first version, a gap between versions, and a time after a key was closed.

A new row's surrogate key is one more than the largest surrogate key in the table at that moment.

## Merging

After a `corrected` or `inserted` step, look at the versions of that key again. While two versions touch (one ends exactly where the next starts) and have equal values, merge them: keep the row with the smaller surrogate key, give it the earlier start and the later end, delete the other row, and count one `merged`. Repeat until no such pair is left. Versions separated by a gap are never merged.

So a change before the first version, with the same values as that version, counts one `inserted` and one `merged`, and the existing row ends up starting earlier.

## Order

- Apply the changes in time order. Changes at the same time apply in feed order.
- When several changes have the same key and the same time, only the last one in feed order is applied. Each of the others counts as `superseded` and writes nothing.
- Running the same feed a second time counts zero `inserted`, `corrected` and `merged`.
- Versions of a key never overlap.

## Re-pointing facts

After history changes, a fact row can point at the wrong version or at a deleted one. For every row of a fact table, find the version of its key that covers the fact's date, and store that version's surrogate key on the row. When no version covers the date, or the key is unknown, store null. Return how many rows changed value. A row that was null and stays null has not changed.

## Interface contract

Depends on `warehouse.sqlutil.ident`. That file is already in the workspace. Do not rewrite it. This spec adds one module.

### warehouse/scd2_backdated.py

- `apply_backdated(con, *, dest: str, key: str, attrs: list[str], sk: str, changes: str, when: str = "effective_at") -> dict[str, int]` — apply the table named `changes` to the SCD2 table named `dest`. Return a dict with exactly the keys `inserted`, `corrected`, `merged`, `unchanged`, `superseded`.
- `rekey_facts(con, *, fact: str, fact_key: str, fact_date: str, fact_sk: str, dim: str, dim_key: str, dim_sk: str) -> int` — re-point the table named `fact`. `fact_key`, `fact_date` and `fact_sk` are its business key, date and surrogate key columns. `dim_key` and `dim_sk` are the matching columns of the dimension. Return the number of rows whose surrogate key changed.

Tables and columns:

- The table named by `dest` has the surrogate key column named by `sk`, the business key named by `key`, the columns in `attrs`, `effective_from`, `effective_to`, and `is_current`. The two time columns are timestamps.
- The table named by `changes` has the business key, the columns in `attrs`, and the `when` column, which may be a date, a timestamp, or text. Feed order is the order the rows were inserted.
- Sample feed: `data/policyholder_backdated.csv`, applied to `dim_policyholder` built from `data/policyholders.csv` with `warehouse.dims.build_scd2` (surrogate keys 1 to 5). One run returns `inserted` 4, `corrected` 1, `merged` 2, `unchanged` 1, `superseded` 1. Afterwards `PH001` has three versions with surrogate keys 1, 6 and 2, in time order, and `PH006` has surrogate key 7.
