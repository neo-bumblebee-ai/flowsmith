# Northwind Assurance

A synthetic property, casualty and trade-credit warehouse for a fictional insurer, on DuckDB. This is the reference solution. FlowSmith's [specs](../../specs) ask the agents to rebuild it from a skeleton, and the tests here grade what they write.

| Folder | What is in it |
| --- | --- |
| [`warehouse/`](warehouse) | The modules the specs ask for |
| [`tests/`](tests) | The hidden tests. The agent that writes the code never sees them |
| [`data/`](data) | Small invented feeds. Each row is there to test one rule |
| [`dq/`](dq) | The data-quality rules, as YAML |
| [`initial_load/`](initial_load) | The one-time history load, row by row or in bulk |

The [code map](../../docs/CODE_MAP.md#the-reference-warehouse) has one line on every file, and the [spec table](../../docs/CODE_MAP.md#the-specs) links each spec to its module and tests.

Run it from the repo root:

```bash
make daily-load
uv run pytest examples/northwind/tests -q
```
