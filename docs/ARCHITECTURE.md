# Architecture

FlowSmith is an agent harness for data-engineering work. It is not a general code generator. A spec describes a warehouse change. Six named agents run it: Riya, Ava, Dev, Tess, Dex, and Leo. The reference specs build the Northwind Assurance warehouse in order.

## Loop

```text
Riya -> Ava -> Dev -> Tess -> Dex -> Leo
                         ^         |
                         +---------+  test, ruff, or contract-name failure
              ^          |
              +----------+  contract.yaml dropped a name the spec required
```

- **Riya** (Requirements Analyst) writes `requirements.md`.
- **Ava** (Architect) writes `design.md` and `contract.yaml`.
- **Dev** (Developer) writes the modules named in the contract.
- **Tess** (Code Reviewer and Tester) runs the hidden oracle tests, the contract check, and ruff.
- **Dex** (Deploy/CI-CD) writes the local SQL note and version file. Dex does not push.
- **Leo** (Production Launch Lead) opens a local DuckDB prod file and writes `launch_report.md`.

Budgets are steps (model calls and tool calls), iterations, tokens, and an estimated cost. The mock provider reports a cost of zero. Live adapters use a small public price table and label the figure as an estimate.

## MCP

The harness does not import the workspace tools directly. `flowsmith.mcp_client` starts `python -m flowsmith.mcp_server` over stdio and calls:

| Tool | Role |
| --- | --- |
| `list_files`, `read_file`, `write_file` | Files inside the workspace |
| `run_tests` | `python -m pytest` only |
| `query_sql` | One read-only DuckDB statement |

The server process does not inherit API keys. Pytest is started with a filtered environment. The same path and secret checks exist in the server, so a write that skipped the harness still fails closed.

## Providers

`MockProvider` is the default. For the seven bundled specs it returns the reference files in `examples/northwind`. One spec, `facts_and_late_arrivals`, rewrites `WATERMARK_OP` to `>=` on iteration 1 so the exclusive-watermark test fails. Iteration 2 restores `>`.

`AnthropicProvider` is the default live provider. It uses the Anthropic Messages API (`claude-opus-5-5` unless `--model` or flowsmith.toml says otherwise), streams each call, and puts a `cache_control` breakpoint on the stable system prefix. `OpenAIProvider` posts to its own API. `OllamaProvider` uses `http://localhost:11434/v1` and sends no API key.

Selecting any provider other than `mock` runs live mode: each role calls the model. Dev is the only role that writes warehouse code. The reference pytest files grade the result and are not part of any prompt. Tess checks contract names before pytest. CI stays on `mock`. No live score is stored in this repo.

## Warehouse

`flowsmith eval` copies `examples/northwind` without the generated modules, then applies the specs in filename order. Each successful spec is a commit on `flowsmith/northwind`. The branch and `pr.md` stay in the run directory.

The modules are ordinary Python: staging, SCD2 dimensions, facts, snapshots, quality rules, batch control, quarantine, corrections, and a stream consumer. DuckDB is the batch engine. The stream's default serving store is also DuckDB. Postgres is used when `SERVING_DSN` is set, which is how the Docker demo feeds Superset.

## What v0.1 does not do

- The model does not choose arbitrary tools. The harness does.
- Lessons are appended text, not updated skill packs.
- Live-model quality is not measured here. The eval table is the mock run.
- CI does not start Redpanda, Postgres, or Superset.
