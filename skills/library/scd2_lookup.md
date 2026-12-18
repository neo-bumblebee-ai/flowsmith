---
name: scd2_lookup
applies_to:
  - facts_and_late_arrivals
  - conformed_dimensions
  - effective_from
  - lookup_as_of
  - BinderException
---

# SCD2 lookup

`lookup_as_of` reads `effective_from` and `effective_to` on the table you pass. Those columns exist on `dim_policyholder`, `dim_buyer`, `dim_policy`, and `dim_credit_limit`. They do not exist on `dim_country`.

```python
holder = lookup_as_of(
    con,
    "dim_policyholder",
    "policyholder_id",
    policyholder_id,
    str(posted_at),
    ["policyholder_sk", "country_code"],
)
```

A row is effective when `as_of >= effective_from` and (`effective_to` is null or `as_of < effective_to`).

Don't do this: pass `dim_country`, or any table whose DESCRIBE has no `effective_from`. The error `column "effective_from" not found (candidate: country_code)` means the table argument is wrong. Do not edit the seeded `dims.py`.
