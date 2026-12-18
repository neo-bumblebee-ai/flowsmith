---
name: staging_varchar
applies_to:
  - staging_ingest
  - data_quality
  - facts_and_late_arrivals
  - VARCHAR
  - written_amount
  - BinderException
---

# Staging columns are VARCHAR

`stage_file` loads every CSV with `all_varchar=true`. Every `stg_*` column is VARCHAR, including amounts and dates.

```python
con.execute(
    "SELECT COUNT(*) FROM stg_premiums WHERE TRY_CAST(written_amount AS DOUBLE) < ?",
    [0],
)
con.execute(
    "SELECT * FROM stg_premiums WHERE TRY_CAST(posted_at AS TIMESTAMP) >= ?",
    [as_of],
)
```

Don't do this: `WHERE written_amount < ?` with an integer. DuckDB raises BinderException, VARCHAR vs INTEGER.
