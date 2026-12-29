<!-- Built by scripts/build_maps.py. Do not edit by hand. -->
# Code map

Every source file, with one line on what it is for. The [README](../README.md) explains the project; [docs](README.md) lists the reports and results.

**New here?** Read a spec, then the module it asks for, then the tests that grade it. To follow a run through the harness, start at [`cli.py`](../src/flowsmith/cli.py), then [`evals.py`](../src/flowsmith/evals.py) and [`team.py`](../src/flowsmith/team.py).

- [The specs](#the-specs)
- [The harness](#the-harness): `src/flowsmith/`
- [The reference warehouse](#the-reference-warehouse): `examples/northwind/`
- [Dashboards and Docker](#dashboards-and-docker): `deploy/`
- [Scripts](#scripts): `scripts/`
- [Tests of the harness](#tests-of-the-harness): `tests/`
- [Agent skills](#agent-skills): `skills/`
- [Project skills](#project-skills): `.claude/skills/`
- [Settings](#settings)

## The specs

Each spec is the brief the agents get. They run in this order, and each builds on the ones before it.

| # | Spec | What it asks for | Reference code | Hidden tests |
| ---: | --- | --- | --- | --- |
| 1 | [`staging_ingest`](../specs/01_staging_ingest.md) | Stage Northwind extracts with schema checks | [`sqlutil.py`](../examples/northwind/warehouse/sqlutil.py), [`staging.py`](../examples/northwind/warehouse/staging.py) | [`test_staging.py`](../examples/northwind/tests/test_staging.py) |
| 2 | [`conformed_dimensions`](../specs/02_conformed_dimensions.md) | Conformed dimensions, including SCD2 parties and credit limits | [`dims.py`](../examples/northwind/warehouse/dims.py) | [`test_dims.py`](../examples/northwind/tests/test_dims.py) |
| 3 | [`facts_and_late_arrivals`](../specs/03_facts_and_late_arrivals.md) | Premium and claim facts, watermarks, and late policies | [`quarantine.py`](../examples/northwind/warehouse/quarantine.py), [`incremental.py`](../examples/northwind/warehouse/incremental.py), [`facts.py`](../examples/northwind/warehouse/facts.py) | [`test_facts.py`](../examples/northwind/tests/test_facts.py), [`test_incremental.py`](../examples/northwind/tests/test_incremental.py) |
| 4 | [`credit_and_snapshots`](../specs/04_credit_and_snapshots.md) | Credit decisions and snapshot facts | [`snapshots.py`](../examples/northwind/warehouse/snapshots.py) | [`test_snapshots.py`](../examples/northwind/tests/test_snapshots.py) |
| 5 | [`data_quality`](../specs/05_data_quality.md) | Declarative data-quality rules | [`quality.py`](../examples/northwind/warehouse/quality.py), [`rules.yaml`](../examples/northwind/dq/rules.yaml) | [`test_quality.py`](../examples/northwind/tests/test_quality.py) |
| 6 | [`operate_and_correct`](../specs/06_operate_and_correct.md) | Restartable batches, feedback files, and corrections | [`batch.py`](../examples/northwind/warehouse/batch.py), [`corrections.py`](../examples/northwind/warehouse/corrections.py), [`pipeline.py`](../examples/northwind/warehouse/pipeline.py) | [`test_e2e.py`](../examples/northwind/tests/test_e2e.py) |
| 7 | [`streaming_serving`](../specs/07_streaming_serving.md) | In-memory stream, dead letters, and serving aggregates | [`streaming.py`](../examples/northwind/warehouse/streaming.py), [`kafka_io.py`](../examples/northwind/warehouse/kafka_io.py), [`serving_postgres.py`](../examples/northwind/warehouse/serving_postgres.py) | [`test_streaming.py`](../examples/northwind/tests/test_streaming.py) |
| 8 | [`scd2_merge`](../specs/08_scd2_merge.md) | Incremental SCD2 merge from a change feed | [`scd2_merge.py`](../examples/northwind/warehouse/scd2_merge.py) | [`test_scd2_merge.py`](../examples/northwind/tests/test_scd2_merge.py) |
| 9 | [`schema_drift`](../specs/09_schema_drift.md) | Detect and handle schema drift in an extract | [`schema_drift.py`](../examples/northwind/warehouse/schema_drift.py) | [`test_schema_drift.py`](../examples/northwind/tests/test_schema_drift.py) |
| 10 | [`cdc_dedupe`](../specs/10_cdc_dedupe.md) | Apply a CDC feed with duplicates, out-of-order events, and deletes | [`cdc.py`](../examples/northwind/warehouse/cdc.py) | [`test_cdc.py`](../examples/northwind/tests/test_cdc.py) |
| 11 | [`daily_load`](../specs/11_daily_load.md) | One automated daily load across batch, SCD2 merge, CDC, and drift-gated premiums | [`daily.py`](../examples/northwind/warehouse/daily.py) | [`test_daily.py`](../examples/northwind/tests/test_daily.py) |
| 12 | [`reporting`](../specs/12_reporting.md) | Reporting marts and one export on top of the facts and dimensions | [`reporting.py`](../examples/northwind/warehouse/reporting.py) | [`test_reporting.py`](../examples/northwind/tests/test_reporting.py) |
| 13 | [`earned_premium`](../specs/13_earned_premium.md) | Earn premium day by day across endorsements and cancellations | [`earning.py`](../examples/northwind/warehouse/earning.py) | [`test_earning.py`](../examples/northwind/tests/test_earning.py), [`test_earning_fuzz.py`](../examples/northwind/tests/test_earning_fuzz.py) |
| 14 | [`scd2_backdated`](../specs/14_scd2_backdated.md) | Apply backdated changes to SCD2 history and re-point the facts | [`scd2_backdated.py`](../examples/northwind/warehouse/scd2_backdated.py) | [`test_scd2_backdated.py`](../examples/northwind/tests/test_scd2_backdated.py), [`test_scd2_backdated_fuzz.py`](../examples/northwind/tests/test_scd2_backdated_fuzz.py) |
| 15 | [`loss_triangle`](../specs/15_loss_triangle.md) | Build a paid-loss triangle and project ultimate losses | [`triangle.py`](../examples/northwind/warehouse/triangle.py) | [`test_triangle.py`](../examples/northwind/tests/test_triangle.py), [`test_triangle_fuzz.py`](../examples/northwind/tests/test_triangle_fuzz.py) |

## The harness

The agents, the loop that runs them, and the limits on what they may do.

| File | What it is |
| --- | --- |
| [`__init__.py`](../src/flowsmith/__init__.py) | FlowSmith: an agent harness for data-engineering specs. |
| [`aliases.py`](../src/flowsmith/aliases.py) | Previous role identifiers. |
| [`autopilot.py`](../src/flowsmith/autopilot.py) | Supervised loop over a queue of specs. |
| [`catalog.py`](../src/flowsmith/catalog.py) | Bundled spec scenarios. The mock provider replays these files. |
| [`cli.py`](../src/flowsmith/cli.py) | FlowSmith command line. |
| [`dev_skill.py`](../src/flowsmith/dev_skill.py) | Dev build playbook and the validate-before-write loop. |
| [`edits.py`](../src/flowsmith/edits.py) | Apply Dev's search/replace edits to the files it already wrote. |
| [`evals.py`](../src/flowsmith/evals.py) | Run the Northwind specs in order and summarize the real results. |
| [`grade.py`](../src/flowsmith/grade.py) | Grade a Dev artifact directory with the hidden reference tests. |
| [`guardrails.py`](../src/flowsmith/guardrails.py) | Guardrail checks. Every decision includes the reason it fired or passed. |
| [`lesson_clusters.py`](../src/flowsmith/lesson_clusters.py) | Group repeated `lessons.md` notes and draft skill-pack changes for a person to review. |
| [`lessons.py`](../src/flowsmith/lessons.py) | Append-only notes captured after a failed iteration. |
| [`lint.py`](../src/flowsmith/lint.py) | Deterministic Ruff fix and check. No model calls and no budget steps. |
| [`live.py`](../src/flowsmith/live.py) | Live-model helpers and the hidden-test contract check. |
| [`loop.py`](../src/flowsmith/loop.py) | Shared run helpers. The six-role sequence lives in `flowsmith.team`. |
| [`mcp_client.py`](../src/flowsmith/mcp_client.py) | Call the FlowSmith MCP server over stdio. |
| [`mcp_server.py`](../src/flowsmith/mcp_server.py) | MCP server: workspace files, pytest, and read-only DuckDB SQL. |
| [`models.py`](../src/flowsmith/models.py) | Shared types for a FlowSmith run. |
| [`parsing.py`](../src/flowsmith/parsing.py) | Parse JSON objects from model output. Model text is data, never a command. |
| [`pass_cache.py`](../src/flowsmith/pass_cache.py) | Remember live passes so a rerun does not pay for a spec that already passed. |
| [`plan_gate.py`](../src/flowsmith/plan_gate.py) | Plan review and the contract findings Tess sends back. |
| [`policy.py`](../src/flowsmith/policy.py) | Load guardrails.yaml into a typed policy. |
| [`pricing.py`](../src/flowsmith/pricing.py) | Model prices, loaded from pricing.toml. No other module keeps a price. |
| [`pricing.toml`](../src/flowsmith/pricing.toml) | Model prices. The only place they live. |
| [`prompts.py`](../src/flowsmith/prompts.py) | Prompts shared by the mock provider and the live adapters. |
| [`providers.py`](../src/flowsmith/providers.py) | LLM providers. Mock is the default so CI and demos need no API key. |
| [`publish.py`](../src/flowsmith/publish.py) | Local git branch, pull-request markdown, and an optional GitHub open. |
| [`role_config.py`](../src/flowsmith/role_config.py) | Per-role provider and model settings for a live eval. |
| [`roles.py`](../src/flowsmith/roles.py) | Named personas, their prompts, and the contract artifact Ava owns. |
| [`schedule.py`](../src/flowsmith/schedule.py) | Group specs into waves: every spec in a wave needs only specs from earlier waves. |
| [`skeletons.py`](../src/flowsmith/skeletons.py) | Signature stubs for the two specs that kept inventing a different shape. |
| [`skill_library.py`](../src/flowsmith/skill_library.py) | Short playbooks Dev and Tess load for a spec and for the latest failure. |
| [`skills/__init__.py`](../src/flowsmith/skills/__init__.py) | Skill packs (SKILL.md) and the callable data-engineering skill library. |
| [`skills/catalog/__init__.py`](../src/flowsmith/skills/catalog/__init__.py) | Built-in data-engineering skills. Synthetic Northwind data and local DuckDB only. |
| [`skills/catalog/dq_rules.py`](../src/flowsmith/skills/catalog/dq_rules.py) | Read-only checks: required columns are present and the grain is unique. |
| [`skills/catalog/idempotent_restart.py`](../src/flowsmith/skills/catalog/idempotent_restart.py) | Reload a CSV into a table by key. A second run with the same file does not add rows. |
| [`skills/catalog/staging_ingest.py`](../src/flowsmith/skills/catalog/staging_ingest.py) | Stage synthetic CSV extracts into DuckDB. Replace is idempotent. Append adds rows. |
| [`skills/catalog/star_schema_build.py`](../src/flowsmith/skills/catalog/star_schema_build.py) | Build one conformed table from a staging table. The load replaces the destination. |
| [`skills/context.py`](../src/flowsmith/skills/context.py) | Workspace guard for a skill run. Local DuckDB only. No shell and no network. |
| [`skills/loader.py`](../src/flowsmith/skills/loader.py) | Load versioned SKILL.md packs on demand. |
| [`skills/playbooks/__init__.py`](../src/flowsmith/skills/playbooks/__init__.py) | Versioned playbooks rendered into a role prompt at run time. |
| [`skills/playbooks/dev_build.md`](../src/flowsmith/skills/playbooks/dev_build.md) | The build playbook Dev follows. |
| [`skills/registry.py`](../src/flowsmith/skills/registry.py) | Discover versioned skills and reject duplicates. |
| [`skills/runner.py`](../src/flowsmith/skills/runner.py) | Execute a named skill and record the run. |
| [`team.py`](../src/flowsmith/team.py) | Riya, Ava, Dev, Tess, Dex, and Leo, in that order. |
| [`tracing.py`](../src/flowsmith/tracing.py) | JSONL trace for one spec run. |

## The reference warehouse

The solution the specs are graded against.

| File | What it is |
| --- | --- |
| [`README.md`](../examples/northwind/README.md) | What the reference warehouse is and how to run it. |
| [`dq/rules.yaml`](../examples/northwind/dq/rules.yaml) | The data-quality rules, as data. |
| [`initial_load/__init__.py`](../examples/northwind/initial_load/__init__.py) | The one-time history load, with a switch between two ways of loading the facts. |
| [`initial_load/__main__.py`](../examples/northwind/initial_load/__main__.py) | Command line for the one-time history load. See `initial_load` for what the modes do. |
| [`initial_load/bulk.py`](../examples/northwind/initial_load/bulk.py) | Set-based versions of the four row-at-a-time loaders, for the one-time history load. |
| [`tests/conftest.py`](../examples/northwind/tests/conftest.py) | Make the warehouse package importable when pytest is launched from the repo root. |
| [`tests/fuzz_expected.json`](../examples/northwind/tests/fuzz_expected.json) | Hashes the random-feed tests compare with. |
| [`tests/fuzz_support.py`](../examples/northwind/tests/fuzz_support.py) | Shared plumbing for the random-feed tests. |
| [`tests/test_cdc.py`](../examples/northwind/tests/test_cdc.py) | Hidden tests of `cdc_dedupe`. |
| [`tests/test_daily.py`](../examples/northwind/tests/test_daily.py) | Hidden tests of `daily_load`. |
| [`tests/test_dims.py`](../examples/northwind/tests/test_dims.py) | Hidden tests of `conformed_dimensions`. |
| [`tests/test_e2e.py`](../examples/northwind/tests/test_e2e.py) | Hidden tests of `operate_and_correct`. |
| [`tests/test_earning.py`](../examples/northwind/tests/test_earning.py) | Hidden tests of `earned_premium`. |
| [`tests/test_earning_fuzz.py`](../examples/northwind/tests/test_earning_fuzz.py) | Random premium feeds. Every feed stays inside what the spec defines. |
| [`tests/test_facts.py`](../examples/northwind/tests/test_facts.py) | Hidden tests of `facts_and_late_arrivals`. |
| [`tests/test_incremental.py`](../examples/northwind/tests/test_incremental.py) | Hidden tests of `facts_and_late_arrivals`. |
| [`tests/test_quality.py`](../examples/northwind/tests/test_quality.py) | Hidden tests of `data_quality`. |
| [`tests/test_reporting.py`](../examples/northwind/tests/test_reporting.py) | Hidden tests of `reporting`. |
| [`tests/test_scd2_backdated.py`](../examples/northwind/tests/test_scd2_backdated.py) | Hidden tests of `scd2_backdated`. |
| [`tests/test_scd2_backdated_fuzz.py`](../examples/northwind/tests/test_scd2_backdated_fuzz.py) | Random SCD2 histories and backdated feeds. Every feed stays inside what the spec defines. |
| [`tests/test_scd2_merge.py`](../examples/northwind/tests/test_scd2_merge.py) | Hidden tests of `scd2_merge`. |
| [`tests/test_schema_drift.py`](../examples/northwind/tests/test_schema_drift.py) | Hidden tests of `schema_drift`. |
| [`tests/test_snapshots.py`](../examples/northwind/tests/test_snapshots.py) | Hidden tests of `credit_and_snapshots`. |
| [`tests/test_staging.py`](../examples/northwind/tests/test_staging.py) | Hidden tests of `staging_ingest`. |
| [`tests/test_streaming.py`](../examples/northwind/tests/test_streaming.py) | Hidden tests of `streaming_serving`. |
| [`tests/test_triangle.py`](../examples/northwind/tests/test_triangle.py) | Hidden tests of `loss_triangle`. |
| [`tests/test_triangle_fuzz.py`](../examples/northwind/tests/test_triangle_fuzz.py) | Random claim feeds. Every feed stays inside what the spec defines. |
| [`warehouse/__init__.py`](../examples/northwind/warehouse/__init__.py) | Northwind Assurance warehouse. |
| [`warehouse/batch.py`](../examples/northwind/warehouse/batch.py) | Batch control: one row per step, with resume that skips succeeded steps. |
| [`warehouse/cdc.py`](../examples/northwind/warehouse/cdc.py) | Apply a change-data-capture feed to a current-state table, safely and repeatably. |
| [`warehouse/corrections.py`](../examples/northwind/warehouse/corrections.py) | Reprocess source corrections for rows that were quarantined. |
| [`warehouse/daily.py`](../examples/northwind/warehouse/daily.py) | One automated daily load: the core batch, then every file that landed in the inbox. |
| [`warehouse/dims.py`](../examples/northwind/warehouse/dims.py) | Conformed dimensions, including SCD2 history for parties, policies, and limits. |
| [`warehouse/earning.py`](../examples/northwind/warehouse/earning.py) | Earn written premium over each policy term, day by day, with endorsements and cancellations. |
| [`warehouse/facts.py`](../examples/northwind/warehouse/facts.py) | Transactional facts: premium postings and claim movements, with surrogate lookups. |
| [`warehouse/incremental.py`](../examples/northwind/warehouse/incremental.py) | Watermarks and late-arriving fact rows. |
| [`warehouse/kafka_io.py`](../examples/northwind/warehouse/kafka_io.py) | Optional Redpanda/Kafka broker. Imported only when BROKER=kafka. |
| [`warehouse/pipeline.py`](../examples/northwind/warehouse/pipeline.py) | One batch run: stage, conform, load, check, and publish feedback. |
| [`warehouse/quality.py`](../examples/northwind/warehouse/quality.py) | Declarative data-quality rules with block and warn severities. |
| [`warehouse/quarantine.py`](../examples/northwind/warehouse/quarantine.py) | Reject rows, an outbox feedback file, and notifiers that do not send anything. |
| [`warehouse/reporting.py`](../examples/northwind/warehouse/reporting.py) | Reporting marts on top of the facts and dimensions, and one JSON export for the dashboard. |
| [`warehouse/scd2_backdated.py`](../examples/northwind/warehouse/scd2_backdated.py) | Apply backdated changes to an SCD2 dimension, then point facts at the right version. |
| [`warehouse/scd2_merge.py`](../examples/northwind/warehouse/scd2_merge.py) | Apply a change feed to an existing SCD2 dimension without rebuilding it. |
| [`warehouse/schema_drift.py`](../examples/northwind/warehouse/schema_drift.py) | Detect schema drift in a CSV extract and decide whether to load it. |
| [`warehouse/serving_postgres.py`](../examples/northwind/warehouse/serving_postgres.py) | Optional Postgres serving store for the live demo. |
| [`warehouse/snapshots.py`](../examples/northwind/warehouse/snapshots.py) | Periodic snapshots, the claims accumulating snapshot, and credit-limit facts. |
| [`warehouse/sqlutil.py`](../examples/northwind/warehouse/sqlutil.py) | Small helpers for identifier safety and DuckDB connections. |
| [`warehouse/staging.py`](../examples/northwind/warehouse/staging.py) | Stage CSV extracts into all-varchar tables and check required columns. |
| [`warehouse/streaming.py`](../examples/northwind/warehouse/streaming.py) | Synthetic event stream with an in-memory broker and a restart-safe consumer. |
| [`warehouse/triangle.py`](../examples/northwind/warehouse/triangle.py) | Paid-loss development triangle, age-to-age factors, and projected ultimate losses. |
| [`data/`](../examples/northwind/data) | 26 small synthetic feeds, each row there to test one rule. |

## Dashboards and Docker

Superset, the public gateway and the streaming demo.

| File | What it is |
| --- | --- |
| [`Dockerfile`](../deploy/Dockerfile) | The image for the stream's producer and consumer. |
| [`docker-compose.yml`](../deploy/docker-compose.yml) | Every container, bound to this machine only. |
| [`gateway/default.conf.template`](../deploy/gateway/default.conf.template) | The list of paths a visitor from the internet may open. |
| [`make_env.py`](../deploy/make_env.py) | Write .env for the local demo with random passwords. Prints no values. |
| [`superset/Dockerfile`](../deploy/superset/Dockerfile) | Superset with a Postgres driver and the web files that add click to filter. |
| [`superset/bootstrap.py`](../deploy/superset/bootstrap.py) | Publish the warehouse to Postgres and create the Superset dashboards. No model calls, no cost. |
| [`superset/bundle.py`](../deploy/superset/bundle.py) | Turn a dashboard YAML file into a Superset assets bundle (a zip of YAML files). |
| [`superset/credit_risk_live.yaml`](../deploy/superset/credit_risk_live.yaml) | The live credit dashboard, as code. |
| [`superset/marts.py`](../deploy/superset/marts.py) | The tables Superset reads, built from the same warehouse as docs/report. |
| [`superset/northwind.svg`](../deploy/superset/northwind.svg) | The logo. |
| [`superset/superset_config.py`](../deploy/superset/superset_config.py) | Branding, features and visitor access for Superset. Secrets come from the environment. |
| [`superset/warehouse.yaml`](../deploy/superset/warehouse.yaml) | The Northwind Warehouse dashboard, as code: metrics, filters, charts, layout. |

## Scripts

Build the published pages and measure the tests. None of them calls a model.

| File | What it is |
| --- | --- |
| [`bench_initial_load.py`](../scripts/bench_initial_load.py) | Time the one-time history load both ways, on books of growing size. |
| [`build_fuzz_expected.py`](../scripts/build_fuzz_expected.py) | Record what the reference modules return for the random feeds of the hard tier. |
| [`build_graph.py`](../scripts/build_graph.py) | Build and check FlowSmith's project graph (no model calls, no cost). |
| [`build_hard_tier.py`](../scripts/build_hard_tier.py) | Summarise the hard-tier model comparison and draw its chart. |
| [`build_maps.py`](../scripts/build_maps.py) | Build the maps a visitor finds their way with: docs/CODE_MAP.md and docs/live/README.md. |
| [`build_report.py`](../scripts/build_report.py) | Build the Northwind management report from the warehouse (no model calls, no cost). |
| [`build_run_explorer.py`](../scripts/build_run_explorer.py) | Build docs/explorer/index.html: a self-contained replay of FlowSmith's live runs. |
| [`build_site.py`](../scripts/build_site.py) | Build the site's front page from the committed results (no model calls, no cost). |
| [`mutation_check.py`](../scripts/mutation_check.py) | Mutation check: do the hidden tests notice when the reference warehouse is wrong? |
| [`northwind_book.py`](../scripts/northwind_book.py) | Generate a synthetic Northwind Assurance book for 2024 (no model calls, no real data). |
| [`plot_live_results.py`](../scripts/plot_live_results.py) | Render a live results file as an SVG bar chart of cost and wall time per spec. |
| [`report_template.html`](../scripts/report_template.html) | Template of the warehouse report. |
| [`run_explorer_template.html`](../scripts/run_explorer_template.html) | Template of the run explorer. |
| [`site.css`](../scripts/site.css) | The stylesheet every published page shares. |
| [`site_shared.py`](../scripts/site_shared.py) | The parts every published page shares: one stylesheet and one masthead. |
| [`site_template.html`](../scripts/site_template.html) | Template of the front page. |

## Tests of the harness

Run with `uv run pytest`. No model calls; Docker only in `make containers`.

| File | What it is |
| --- | --- |
| [`conftest.py`](../tests/conftest.py) | Shared test setup. |
| [`test_aliases.py`](../tests/test_aliases.py) | Old role identifiers still resolve and log one deprecation line. |
| [`test_autopilot.py`](../tests/test_autopilot.py) | Autopilot policy: soft loops, hard alerts, ceilings, resume, and stuck detection. |
| [`test_bootstrap.py`](../tests/test_bootstrap.py) | The Superset bootstrap's load checks, without Docker. CI runs the real thing in `containers`. |
| [`test_cli.py`](../tests/test_cli.py) | The command line starts and explains itself. |
| [`test_coercion.py`](../tests/test_coercion.py) | Structured model output is coerced into the string fields the schema names. |
| [`test_cost_savers.py`](../tests/test_cost_savers.py) | Deterministic Tess, the Dev attempt cap, edit retries, the pass cache, and compare. |
| [`test_dev_skill.py`](../tests/test_dev_skill.py) | Validate-before-write and the dev_build playbook. |
| [`test_eval_flags.py`](../tests/test_eval_flags.py) | Choosing which specs an eval runs: `--only`, `--failed` and the latest results file. |
| [`test_grade.py`](../tests/test_grade.py) | Grade command runs the hidden tests against Dev's files. |
| [`test_graph.py`](../tests/test_graph.py) | The project graph must stay consistent with the catalog, reference code and results. |
| [`test_guardrails.py`](../tests/test_guardrails.py) | Paths, commands, secrets, SQL and approval: what the guardrails block. |
| [`test_hard_tier.py`](../tests/test_hard_tier.py) | The committed hard-tier summary and chart must match the result files in docs/live/hard-tier. |
| [`test_hidden_tests.py`](../tests/test_hidden_tests.py) | The reference tests are a hidden oracle: Dev's prompt never contains them unless asked. |
| [`test_initial_load.py`](../tests/test_initial_load.py) | The bulk history load must leave exactly the tables the row-at-a-time load leaves. |
| [`test_lesson_clusters.py`](../tests/test_lesson_clusters.py) | `flowsmith lessons propose`: group repeated notes into a draft and change nothing. |
| [`test_live.py`](../tests/test_live.py) | Live-model prompts, prices, keys and dry runs, without calling a model. |
| [`test_live_team.py`](../tests/test_live_team.py) | Offline live path: fake HTTP through Riya, Ava, Dev, Tess, Dex, and Leo. |
| [`test_maps.py`](../tests/test_maps.py) | The code map and the run list must be current, and every link in the docs must lead somewhere. |
| [`test_parallel_eval.py`](../tests/test_parallel_eval.py) | Parallel spec runs keep separate workspaces and prefix each line. |
| [`test_parsing.py`](../tests/test_parsing.py) | Reading a file list out of messy model output. |
| [`test_plan_gate.py`](../tests/test_plan_gate.py) | Plan review findings, the plan cap, and the text Dev sees on a retry. |
| [`test_providers.py`](../tests/test_providers.py) | Provider choice, keys, caching and pricing, with fake transports. |
| [`test_public_gateway.py`](../tests/test_public_gateway.py) | What a visitor from the internet can reach. Runs without Docker. |
| [`test_readme.py`](../tests/test_readme.py) | The README's offline eval table must match the recorded run. |
| [`test_remap.py`](../tests/test_remap.py) | A file Dev writes under the wrong path is moved or dropped. |
| [`test_report.py`](../tests/test_report.py) | The committed warehouse report must match what the warehouse produces from the generated book. |
| [`test_role_config.py`](../tests/test_role_config.py) | Provider and model settings per role, from flags and TOML. |
| [`test_roles.py`](../tests/test_roles.py) | The six roles, their contracts, and who gets which feedback. |
| [`test_ruff_gate.py`](../tests/test_ruff_gate.py) | Ruff is fixed before Tess. Only unfixable findings go back to Dev. |
| [`test_site.py`](../tests/test_site.py) | The published pages must match the committed results and share one masthead. |
| [`test_skill_harness.py`](../tests/test_skill_harness.py) | The callable skill registry and its workspace guard. |
| [`test_skill_library.py`](../tests/test_skill_library.py) | Which playbook is loaded for a spec or a failure. |
| [`test_stream_containers.py`](../tests/test_stream_containers.py) | The stream path on a real Redpanda broker and a real Postgres serving store. |
| [`test_superset.py`](../tests/test_superset.py) | Superset must show what the warehouse report shows. Runs without Docker. |
| [`test_tess_verdict.py`](../tests/test_tess_verdict.py) | Tess accepts a dict-shaped change list and does not abort on bad JSON. |
| [`test_waves.py`](../tests/test_waves.py) | Waves: specs that do not need each other run side by side on one warehouse, on the mock provider. |

## Agent skills

What each role is told, and the short playbooks Dev and Tess load.

| File | What it is |
| --- | --- |
| [`ava/SKILL.md`](../skills/ava/SKILL.md) | Architect for the execution plan and its contract. |
| [`dev/SKILL.md`](../skills/dev/SKILL.md) | Data engineer who builds the warehouse modules. |
| [`dex/SKILL.md`](../skills/dex/SKILL.md) | Deploy/CI-CD for the local deploy artifacts. |
| [`leo/SKILL.md`](../skills/leo/SKILL.md) | Production launch lead for the local dry-run. |
| [`lessons.md`](../skills/lessons.md) | Notes kept from failed iterations. |
| [`library/duckdb.md`](../skills/library/duckdb.md) | DuckDB from Python |
| [`library/operate_resume.md`](../skills/library/operate_resume.md) | Bad batch, feedback, correction, resume |
| [`library/paths.md`](../skills/library/paths.md) | Paths |
| [`library/quality_rules.md`](../skills/library/quality_rules.md) | Data-quality rules |
| [`library/scd2_lookup.md`](../skills/library/scd2_lookup.md) | SCD2 lookup |
| [`library/staging_varchar.md`](../skills/library/staging_varchar.md) | Staging columns are VARCHAR |
| [`library/streaming_fakebroker.md`](../skills/library/streaming_fakebroker.md) | FakeBroker and publish_demo |
| [`pytest-writer/SKILL.md`](../skills/pytest-writer/SKILL.md) | How FlowSmith tests a warehouse spec. |
| [`python-pipeline/SKILL.md`](../skills/python-pipeline/SKILL.md) | Conventions for small Python warehouse modules. |
| [`riya/SKILL.md`](../skills/riya/SKILL.md) | Requirements analyst for one warehouse spec. |
| [`sql-quality/SKILL.md`](../skills/sql-quality/SKILL.md) | Grain, SCD2, watermarks, and credit-limit checks. |
| [`tess/SKILL.md`](../skills/tess/SKILL.md) | Code reviewer and tester. |

## Project skills

Repeatable jobs on this repo for Claude Code.

| File | What it is |
| --- | --- |
| [`daily-check/SKILL.md`](../.claude/skills/daily-check/SKILL.md) | Free daily health check for FlowSmith: lint, tests, mock eval snapshot, graph consistency, and repo hygiene. |
| [`live-eval/SKILL.md`](../.claude/skills/live-eval/SKILL.md) | Run FlowSmith specs live on Claude, record the results, and open a PR. |
| [`new-spec/SKILL.md`](../.claude/skills/new-spec/SKILL.md) | Add a new FlowSmith spec end to end (spec markdown, reference module, hidden tests, sample data, catalog and layer wiring, mock snapshot). |
| [`ship/SKILL.md`](../.claude/skills/ship/SKILL.md) | Open a PR for the current branch, wait for green checks, squash-merge it, and delete the local branch, remote branch and any worktree. |

## Settings

| File | What it is |
| --- | --- |
| [`flowsmith.toml`](../flowsmith.toml) | Models, budgets and autopilot limits. |
| [`flowsmith.ollama.toml`](../flowsmith.ollama.toml) | The same, with local models. |
| [`guardrails.yaml`](../guardrails.yaml) | What the agents may write and run. |
| [`.env.example`](../.env.example) | The environment variables, with placeholders. |
| [`Makefile`](../Makefile) | Short commands for everything above. |
| [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) | What runs on every push. |
