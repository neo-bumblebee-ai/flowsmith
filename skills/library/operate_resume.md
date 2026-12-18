---
name: operate_resume
applies_to:
  - operate_and_correct
  - run_batch
  - fail_step
---

# Bad batch, feedback, correction, resume

`test_e2e.py` checks three premium counts. Returning 1 where the test expects 5 is `assert 1 == 5`.

- `run_batch(..., "batch-1")` loads the clean file: `premium_rows == 4`.
- `fail_step="facts"` raises `RuntimeError` after dimensions succeeded. Resume must not run dimensions again. `step_row(..., "dimensions")` keeps the same `finished_at`.
- The strict batch of `premiums_bad.csv` still loads every valid premium and returns `premium_rows == 5`. It writes a feedback file containing `PRM005` and `PRM006`, plus the email and webhook stubs. It does not stop at the first reject.
- The correction batch returns `premium_rows == 7` and does not duplicate facts. Open rejects for `PRM005` and `PRM006` are closed.

```python
bad = run_batch(
    db,
    data_dir,
    "batch-bad",
    incoming_premiums=Path(data_dir) / "premiums_bad.csv",
    strict_fk=True,
    rebuild_dims=False,
)
assert bad["premium_rows"] == 5
```

Don't do this: set `premium_rows` to the reject count (1) or rerun a succeeded dimensions step on resume. Paths passed into `run_batch` are joined with `Path(...) / name`, never `str / str`.
