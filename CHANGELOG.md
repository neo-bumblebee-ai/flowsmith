# Changelog

## Unreleased

- A switch for the one-time history load. `python -m initial_load --mode row` runs the reference loaders, one row at a time. `--mode bulk` runs the same seven checkpointed steps with set-based loaders for premiums, claims, credit decisions and credit exposure (`examples/northwind/initial_load/`). `tests/test_initial_load.py` loads the same extracts both ways and fails if any row in any table differs, including rejects and parked late premiums. The report is now built with the bulk load and is byte for byte the page the row load built. `scripts/bench_initial_load.py` records the timings in `docs/initial-load.json`. The fifteen spec'd modules are unchanged.
- A site instead of three loose pages. `docs/index.html` is a new front page that states the benchmark's results, built from the committed result files by `scripts/build_site.py`. The run explorer, project graph and warehouse report share one masthead and stylesheet (`scripts/site.css`), work on a phone, and follow the reader's light or dark setting. A test fails if the front page drifts from the records.
- The warehouse report runs on a generated book. `scripts/northwind_book.py` writes a year of business from one seed: about 1,000 policies, 9,000 premium postings, 2,200 claim transactions and 7,000 monthly credit exposures in three currencies, with the bad rows a real feed carries. `scripts/build_report.py` loads the closing week through `warehouse.daily` in five daily loads and reports premium, loss ratios, paid-loss triangles per currency, credit limits, held-back records and load health. The page ends with reconciliations of independent totals, and a test fails if one breaks.
- Run explorer: adds the nine hidden-test runs of the three-model comparison, a run picker that works on a phone, and an end marker that tells a finished run from one stopped early.
- README: the model-calls section said Dev sees the spec's tests. It does only with `--show-tests`.
- **Fix: the reference tests are now hidden from Dev.** Since 0.1.0, Dev's system prompt contained the full text of each spec's tests, so every recorded live pass was a pass on tests the coder could read. The tests are now left out unless `--show-tests` is passed, results record `tests_visible`, and `tests/test_hidden_tests.py` fails if a test name appears in a Dev prompt. Earlier results are labelled as test-visible in the README, `docs/FAILURE_ANALYSIS.md` and `docs/ABLATIONS.md`.
- Hard tier: specs 13 to 15, `earned_premium`, `scd2_backdated` and `loss_triangle`, each with a reference module, a sample feed, example tests and a random-feed test (60 seeded feeds whose result hashes must match the reference; `scripts/build_fuzz_expected.py`).
- Hard-tier model comparison with hidden tests, three rounds per model, every role on the model: Opus 5.5 9/9 (all first try, $1.64 a spec), Sonnet 5.5 9/9 (6 first try, $0.61), Haiku 5.5 7/9 (5 first try, $0.07). Records in `docs/live/hard-tier/`, summary and chart from `scripts/build_hard_tier.py`.
- All fifteen specs on Haiku 5.5 with hidden tests: 9/15 for $0.73. Hiding the tests exposed sentences in specs 3, 7, 12, 13 and 14 that left a tested detail unstated; they are fixed.
- Mutation check now covers the hard-tier modules: 389/424 (92%).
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
