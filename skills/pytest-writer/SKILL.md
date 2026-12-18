---
name: pytest-writer
version: 0.1.0
description: How FlowSmith tests a warehouse spec.
---

# Pytest writer

- Tests live under `tests/` and import the `warehouse` package.
- Use the CSV files already in `data/`. They are synthetic.
- Assert the grain, the SCD2 version that should have been chosen, and one failure case.
- Write outputs under `tmp_path` so the source files stay unchanged.
- A restart test must show that a succeeded step is not run again and that fact rows are not duplicated.
