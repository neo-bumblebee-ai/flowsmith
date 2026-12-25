# Docs index

Every report, write-up and result file in this repo. For source files, see the [code map](CODE_MAP.md). The project itself is explained in the [README](../README.md).

## Pages to open in a browser

| Page | What it shows | Built by |
| --- | --- | --- |
| [Results](https://neo-bumblebee-ai.github.io/flowsmith/) | The benchmark on one page | [`build_site.py`](../scripts/build_site.py) |
| [Run explorer](https://neo-bumblebee-ai.github.io/flowsmith/explorer/) | Real runs, replayed step by step | [`build_run_explorer.py`](../scripts/build_run_explorer.py) |
| [Warehouse report](https://neo-bumblebee-ai.github.io/flowsmith/report/) | The finished warehouse on a generated year of business | [`build_report.py`](../scripts/build_report.py) |
| [Project graph](https://neo-bumblebee-ai.github.io/flowsmith/graph/) | Specs, modules, tests and results, linked | [`build_graph.py`](../scripts/build_graph.py) |
| [Live dashboard](https://northwind.tail6ad8f5.ts.net) | The same warehouse in Superset. It runs on my own machine, so it can be offline | [`deploy/superset/`](../deploy/superset) |

## Write-ups

| Read | For |
| --- | --- |
| [Architecture](ARCHITECTURE.md) | The loop, providers, budgets and trace format |
| [Failure analysis](FAILURE_ANALYSIS.md) | How the first live run went from 3/7 to 7/7, and where the money goes |
| [Ablations](ABLATIONS.md) | Who should review the plan, measured |
| [Guardrails](GUARDRAILS.md) | What the harness allows and blocks, and why |
| [Data quality](DATA_QUALITY.md) | The declarative rules and the quarantine path |
| [Public dashboard](PUBLIC_DASHBOARD.md) | How the live dashboard is shared, and what a visitor can reach |
| [Plan-first gate](plans/plan-first-gate.md) | The design note behind plan review |

## Results as data

| File | What it holds |
| --- | --- |
| [Live run records](live/README.md) | Every recorded live run, with its pass rate, cost and file |
| [`hard-tier.json`](hard-tier.json) | The three-model comparison, summed from its nine files |
| [`mutation.json`](mutation.json) | Planted bugs the tests caught, and the ones they missed |
| [`eval-results.json`](eval-results.json) | The offline mock run that CI checks against |
| [`initial-load.json`](initial-load.json) | Timings of the one-time history load, both ways |
| [`graph.json`](graph.json) | The project graph as nodes and edges |
| [`report/data.json`](report/data.json) | Every number on the warehouse report |
