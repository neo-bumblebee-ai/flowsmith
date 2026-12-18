---
name: python-pipeline
version: 0.1.0
description: Conventions for small Python warehouse modules.
---

# Python pipeline

- Keep public functions typed. Raise `ValueError` with the missing column names when a schema check fails.
- Use DuckDB for tabular work. Do not shell out and do not open a network connection.
- Stage CSV files as text, then cast at the point of use.
- Upsert facts by business key so a re-run replaces rows instead of duplicating them.
- Pass paths in. Do not hardcode a machine-specific directory.
