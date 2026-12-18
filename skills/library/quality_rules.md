---
name: quality_rules
applies_to:
  - data_quality
  - exposure_within_limit
  - policyholder_no_overlap
  - VARCHAR
  - BinderException
---

# Data-quality rules

Staged columns are VARCHAR. A range check must cast the column before comparing it to a number. The failure `written_amount < ?` with VARCHAR vs INTEGER is that missing cast.

```python
con.execute(
    f"SELECT COUNT(*) FROM {table} WHERE TRY_CAST({column} AS DOUBLE) < ?",
    [float(minimum)],
)
```

A compare rule (`exposure_within_limit` is `utilized_amount <= approved_limit` unless `over_limit_flag`) casts both sides and skips rows whose flag is true:

```python
where = f"NOT (TRY_CAST({left} AS DOUBLE) <= TRY_CAST({right} AS DOUBLE))"
if unless:
    where += f" AND COALESCE({unless}, FALSE) = FALSE"
```

On a single event row, skip the rule when the `unless` field is true, otherwise `float()` both sides and record `rule["id"]` when the comparison fails.

The tests require both of these in `blocking_failures`: `policyholder_no_overlap` for overlapping SCD2 ranges, and `exposure_within_limit` when utilized is over the limit and `over_limit_flag` is false. A flagged over-limit row is not a failure. A clean warehouse has an empty blocking list. Keep each YAML `id` unchanged.

Don't do this: `WHERE written_amount < ?` on a VARCHAR column, or drop `exposure_within_limit` so only `policyholder_no_overlap` fires.
