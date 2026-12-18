---
name: paths
applies_to:
  - credit_and_snapshots
  - operate_and_correct
  - streaming_serving
  - unsupported operand
  - TypeError
---

# Paths

`tests/conftest.py` gives `data_dir` and `rules_path` as `pathlib.Path`. The snapshot test opens the database with `connect(tmp_path / "snap.duckdb")` and passes that Path into `stage_all(con, data_dir)`.

Any argument that might be a `str` has to be wrapped before `/`:

```python
from pathlib import Path

root = Path(data_dir)
csv_path = root / "exposure_month.csv"
db_path = Path(tmp_path) / "snap.duckdb"
feedback = Path(outbox) / f"{batch_id}.txt"
```

`tmp_path / "snap.duckdb"` works because the fixture is already a Path. `data_dir / "premiums_bad.csv"` in the e2e test is the same.

Don't do this: `directory / "file"` when `directory` is a `str`. That is `TypeError: unsupported operand type(s) for /: 'str' and 'str'` at the `/` in snapshots.py. Wrap first: `Path(directory) / "file"`.
