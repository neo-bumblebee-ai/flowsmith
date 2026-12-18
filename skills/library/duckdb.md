---
name: duckdb
applies_to:
  - staging_ingest
  - conformed_dimensions
  - facts_and_late_arrivals
  - credit_and_snapshots
  - data_quality
  - operate_and_correct
  - streaming_serving
  - BinderException
  - con.columns
---

# DuckDB from Python

There is no `con.columns`. That raises AttributeError.

```python
names = [row[0] for row in con.execute("DESCRIBE stg_premiums").fetchall()]
# or: con.execute("PRAGMA table_info('stg_premiums')").fetchall()
# or: con.execute(sql).description  # entry[0] is the column name
rows = con.execute("SELECT COUNT(*) FROM stg_premiums").fetchall()
one = con.execute("DELETE FROM t WHERE id = ?", [value])
```

Load a CSV inside `con.execute` with `read_csv_auto(path, header=true, all_varchar=true)`.

Compare a number or a date with `TRY_CAST(column AS DOUBLE)` or `TRY_CAST(column AS TIMESTAMP)`.

Don't do this: `con.columns`, or `WHERE written_amount < ?` when the column is VARCHAR.
