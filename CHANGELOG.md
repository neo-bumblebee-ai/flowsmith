# Changelog

## Unreleased

- Live re-run of all twelve specs against the stronger tests: 12/12, 47 hidden tests, $15.88 at list price. Two specs now need Dev retries (`facts_and_late_arrivals` 3 attempts, `credit_and_snapshots` 2).
- Stronger hidden tests across staging, facts, incremental load, quarantine, snapshots, data quality, corrections, SCD2 merge, CDC and the daily load. The mutation check went from 249/350 (71%) to 318/350 (91%). Spec 5 now lists the rule keys. Live results recorded before this change were graded by the earlier tests.
- Mutation check (`scripts/mutation_check.py`, `make mutation`): plants small bugs in the reference warehouse and records whether the hidden tests notice. First result: 249/350 caught (71%); survivors are listed in `docs/mutation.json`.
- Spec 12, `reporting`: four report-ready marts (premium by month, claim status, credit watchlist, load health) rebuilt in one transaction, with no amounts added across currencies. `make report` writes the warehouse report page at `docs/report/`, and a test fails if it drifts.
- Spec 11, `daily_load`: one automated load that runs the core batch, then an inbox of SCD2 change feeds, CDC files, and drift-gated premium files. `make daily-load` runs it on a sample inbox, and the daily check runs it every day. Live on Claude Opus 5.5 it passed on the first Dev attempt (2 hidden tests, $1.48 at list price).
- Project graph (`scripts/build_graph.py`, `docs/graph.json`): spec, module, test and result nodes, `--check` for wiring and `--impact` for change reach. Project skills in `.claude/skills` for new specs, live evals, shipping a PR and a free daily check.
- Three harder specs: `scd2_merge` (incremental SCD2 merge from a change feed), `schema_drift` (detect and decide on added, missing, reordered and mistyped columns), and `cdc_dedupe` (duplicate, out-of-order and deleted change events). Each has a reference module, hidden tests, and sample data. The mock eval is 10/10. Live on Claude Opus 5.5 all three passed on the first Dev attempt (11 hidden tests, $3.45 at list price). `streaming_serving` run five times live: 4/5 pass, $7.50 total.

## 0.1.0

First public release.

- Six-agent harness (Riya, Ava, Dev, Tess, Dex, Leo) with a bounded review loop, guardrails on writes, commands and PRs, and hidden reference tests per spec.
- Providers: mock (offline default), `claude-code` (signed-in login, no key), `anthropic`, `openai`, `ollama`.
- Live eval on Claude Opus 5.5: 7/7 specs, $7.33 at list price. Record in `docs/live/`.
- Harness fixes found by the first 3/7 live run: budget checked before a model call instead of after, a locked-column parser fix, and a launch gate that follows harness evidence. See `docs/FAILURE_ANALYSIS.md`.
- Plan-review ablation (`--plan-review-provider`, `--plan-review-model`): objections must cite the spec to block, and block once. See `docs/ABLATIONS.md`.
- Run Explorer: an interactive replay of the live runs at `docs/explorer/`.
- The repository does not accept pull requests. Issues and forks are welcome.
