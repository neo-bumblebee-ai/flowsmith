# FlowSmith

[![CI](https://github.com/neo-bumblebee-ai/flowsmith/actions/workflows/ci.yml/badge.svg)](https://github.com/neo-bumblebee-ai/flowsmith/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**An agent harness that turns a data-engineering spec into a tested, reviewed pipeline, and measures how well it did.**

Six named agents share one bounded loop: **Riya** (requirements), **Ava** (architecture), **Dev** (code), **Tess** (review and tests), **Dex** (deploy), and **Leo** (launch). Guardrails sit on every file write, every command, and the decision to open a pull request. Hidden reference tests grade every spec, so a pass means the code works, not that a model said it does.

![FlowSmith Run Explorer: a timeline of one live run](docs/img/explorer-preview.svg)

## Find your way around

**Look at it in the browser.** Nothing to install:

| Page | What you see |
| --- | --- |
| **[Results](https://neo-bumblebee-ai.github.io/flowsmith/)** | The benchmark on one page. Start here. |
| **[Run explorer](https://neo-bumblebee-ai.github.io/flowsmith/explorer/)** | Real runs replayed: every agent call, tool call and guardrail check, and the cost by agent. |
| **[Warehouse report](https://neo-bumblebee-ai.github.io/flowsmith/report/)** | What the specs build, run on a generated year of business: premium, loss ratios, loss triangles, credit limits, daily loads and reconciliations. |
| **[Live dashboard](https://northwind.tail6ad8f5.ts.net)** | The same warehouse in Superset, on a computer or a phone. Click any chart to filter the rest. It runs on my own machine, so it can be offline; [screenshots](#superset-dashboards) are below. |
| **[Project graph](https://neo-bumblebee-ai.github.io/flowsmith/graph/)** | Every spec, the modules it builds, the tests that grade it and its latest result. |

**Find something in the repo:**

| Looking for | Go to |
| --- | --- |
| Any source file, and what it is for | [Code map](docs/CODE_MAP.md) |
| Any report, write-up or result file | [Docs index](docs/README.md) |
| The fifteen specs, with their code and tests | [Spec table](docs/CODE_MAP.md#the-specs), or the files in [`specs/`](specs) |
| The agents and the loop that runs them | [`src/flowsmith/`](src/flowsmith), explained in [Architecture](docs/ARCHITECTURE.md) |
| The warehouse they are graded against | [`examples/northwind/`](examples/northwind) |
| The recorded live runs, with pass rates and costs | [`docs/live/`](docs/live) |
| The dashboards, as code | [`deploy/superset/`](deploy/superset) |
| What changed, and when | [Changelog](CHANGELOG.md) |

**On this page:**

- **Start:** [At a glance](#at-a-glance) · [Quickstart](#60-second-quickstart)
- **Results:** [Hidden tests](#live-results-with-hidden-tests) · [Earlier runs](#earlier-live-runs-dev-could-read-the-tests) · [Do the tests catch bugs?](#do-the-hidden-tests-catch-bugs) · [Offline eval](#offline-eval-mock-provider)
- **How it works:** [Architecture](#architecture) · [The loop](#what-the-loop-does) · [Guardrails](#guardrails) · [Project graph](#project-graph) · [Design decisions](#design-decisions)
- **The warehouse:** [Northwind Assurance](#northwind-assurance) · [Daily load](#daily-load) · [Reporting](#reporting) · [Superset dashboards](#superset-dashboards)
- **Run it:** [Live evals](#live-evals) · [Autopilot](#autopilot)
- **The rest:** [Roadmap](#roadmap) · [Security](#security) · [Docs](#docs) · [Scope](#scope) · [License](#license)

## At a glance

- **Three models, three hard specs, tests hidden from the coder.** Opus 5.5 passed 9 of 9 runs on its first attempt at $1.64 a spec. Sonnet 5.5 passed 9 of 9 but needed retries on one spec, at $0.61. Haiku 5.5 passed 7 of 9 at $0.07. [Results](#live-results-with-hidden-tests).
- **I caught my own harness showing the tests to the coder.** Until December 2026, Dev's prompt contained the reference tests, so every earlier pass was a pass on tests the model could read. They are hidden now. On the same three specs Haiku went from 3 of 3 first-try passes to 5 of 9. [What happened](#the-tests-were-not-hidden).
- **Earlier runs, tests visible to Dev:** 12/12 specs on Opus 5.5 for $15.88. [Record](#earlier-live-runs-dev-could-read-the-tests).
- **The first live run passed 3/7.** The fixes were all in the harness, not the model or the tests: a budget that discarded paid work, a parser bug, and a launch gate that vetoed green builds. [Failure analysis](docs/FAILURE_ANALYSIS.md).
- **Plan review was 30% of the spend and changed no outcome.** A cheaper, stricter reviewer moved cost onto the planner until its objections were bounded. [Ablations](docs/ABLATIONS.md).
- **I tested the tests.** Planting small bugs in the reference code showed the hidden tests caught 71% of them. After strengthening them it is 93% (396 of 424). [What that means](#do-the-hidden-tests-catch-bugs).
- **Offline by default.** The mock provider replays reference files, so CI runs the whole loop with no API key and no spend.
- **Everything is synthetic.** The domain is Northwind Assurance, a fictional property, casualty and trade-credit insurer. The specs build one star schema: SCD2 dimensions, premium and claim facts, credit snapshots, declarative data-quality rules, restartable batches, and a streaming serving path.

## 60-second quickstart

No API key. From a clone of this repo:

```bash
uv sync
uv run flowsmith eval
uv run flowsmith trace show runs/eval/facts_and_late_arrivals
```

`flowsmith` and `fs` are the same command. The eval writes `runs/eval/pr.md` (status `pending_approval` until you pass `--approve`) and a git branch `flowsmith/northwind` inside `runs/eval/workspace`. Opening a GitHub pull request is `--open-pr` and stays off unless you also pass `--approve` and set `GITHUB_TOKEN` and `GITHUB_REPOSITORY`.

To run the specs yourself, in order, on one workspace:

```bash
uv run flowsmith run specs/*.md --approve
```

`flowsmith eval --all --waves` builds the warehouse in eight waves instead of fifteen steps. A spec waits only for the specs whose modules or tests it imports (`src/flowsmith/schedule.py`), so specs that do not need each other run at the same time, at most `--jobs` at once (default 7). Each spec works on its own copy of the shared workspace, without the files of specs later in filename order, and its changes are merged back and committed in filename order when its wave ends. On the mock provider each spec gets the same result and step count as in the plain sequence, and the branch commits the same modules and tests; only the handoff notes (`requirements.md`, `design.md`, `contract.yaml`, `launch_report.md`) are the last committed spec's. `tests/test_waves.py` checks this on two subsets, one with a spec that runs ahead of filename order. The mock eval is CPU-bound, so waves do not make it faster on a laptop; the time saved is waiting on models, and no live run with `--waves` has been recorded yet.

## Live results with hidden tests

![Hard tier: pass rate against cost per spec for Haiku, Sonnet and Opus](docs/img/hard-tier.svg)

The hard tier is three specs with more rules than the first twelve: `earned_premium` (earn premium by day across endorsements and cancellations), `scd2_backdated` (rewrite SCD2 history in the middle and re-point the facts) and `loss_triangle` (a paid-loss triangle, age-to-age factors and projected ultimates). Each is graded by example tests and by 60 seeded random feeds whose results must match the reference module ([how](#random-feed-tests)).

Every model got the same settings: all six roles on that model, the tests hidden from Dev, at most three Dev attempts, a $3 cap per spec, and three independent rounds (`flowsmith eval --only earned_premium,scd2_backdated,loss_triangle --live --jobs 3 --grade --force --budget-tokens 400000 --model <id>`). The records are in [`docs/live/hard-tier/`](docs/live/hard-tier), and `scripts/build_hard_tier.py` turns them into [`docs/hard-tier.json`](docs/hard-tier.json) and the chart.

| Model | Passed | First try | Cost per spec | Total |
| --- | ---: | ---: | ---: | ---: |
| Haiku 5.5 | 7/9 | 5/9 | $0.07 | $0.60 |
| Sonnet 5.5 | 9/9 | 6/9 | $0.61 | $5.50 |
| Opus 5.5 | 9/9 | 9/9 | $1.64 | $14.72 |

Passes out of three rounds, with first-try passes in brackets:

| Spec | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 |
| --- | ---: | ---: | ---: |
| earned_premium | 1 (0) | 3 (0) | 3 (3) |
| scd2_backdated | 3 (2) | 3 (3) | 3 (3) |
| loss_triangle | 3 (3) | 3 (3) | 3 (3) |

What I take from it:

- **One spec does the separating.** `earned_premium` has the most interacting rules (seven reject reasons in a fixed order, cumulative rounding, cancellations that cut every layer short). Only Opus got it right first time. Sonnet always got there with the test feedback. Haiku got there once in three.
- **First try is the blind number.** Dev never sees the test files. When an attempt fails, it gets a short summary of pytest's output: the failing test names, the failing line, and up to eight lines of the assertion message. So "passed" means passed with that feedback, as a developer works from a CI log.
- **Price is not a straight line.** Sonnet costs about a third of Opus per spec and ended in the same place here. Haiku costs a twenty-fifth and failed two runs.
- **It is a small sample.** Nine runs per model on three specs. The gap on `earned_premium` is consistent across rounds. The rest is too close to rank.

A fourth Haiku pass over these three specs, inside the 15-spec run below, passed one of three (it failed `loss_triangle` that time). I have not folded it into the table, because the other models have no fourth round.

### All fifteen specs on Haiku 5.5

One run of every spec with the tests hidden, every role on `claude-haiku-5-5`, same limits as above. The record is [`docs/live/claude-code-claude-haiku-5-5_hidden-all.json`](docs/live/claude-code-claude-haiku-5-5_hidden-all.json).

**9 of 15 passed, 4 on the first try, for $0.73.** The six failures were `facts_and_late_arrivals`, `data_quality`, `streaming_serving`, `cdc_dedupe`, `earned_premium` and `loss_triangle`.

Read this one with care. The first twelve specs were written while Dev could see the tests, so a test could rely on a detail the spec never stated. Hiding the tests exposed five such sentences across specs 3, 7, 12, 13 and 14, and I fixed them. The `facts_and_late_arrivals` failure is one of those gaps: the spec did not name the reject source the test filters on. After the fix a re-run of that spec passed on its second attempt ([record](docs/live/claude-code-claude-haiku-5-5_hidden-facts-rerun.json)). Others may remain, so this number is a floor for Haiku on those twelve.

### The first twelve specs on Fable 5.2, Opus 5.5 and Sonnet 5.5

One round per model on the first twelve specs, tests hidden, every role on the model, at most three Dev attempts, run on 2026-12-21 after the spec fixes above.

| Model | Passed | First try | Cost | Record |
|---|---:|---:|---:|---|
| `claude-fable-5-2` | 12 of 12 | 7 | $32.06 | [record](docs/live/claude-code-claude-fable-5-2_hidden-first12.json) |
| `claude-opus-5-5` | 11 of 12 | 7 | $15.52 | [record](docs/live/claude-code-claude-opus-5-5_hidden-first12.json) |
| `claude-sonnet-5-5` | 10 of 12 | 6 | $6.97 | [record](docs/live/claude-code-claude-sonnet-5-5_hidden-first12.json) |

Costs are at list price. Fable 5.2 is priced at twice Opus 5.5, so its cap was $5 a spec against $3 for the others. No run was stopped by a cost cap. Haiku 5.5 passed 8 of these twelve in its earlier run, before three of them were clarified, so it is not a like-for-like fourth row.

The three failures:

- `streaming_serving`, Opus 5.5 and Sonnet 5.5. In both, Dev published events of its own and not the seven the spec lists. Opus's second decision had the type `decline`, which the event rules reject, so the approval rate counted one decision where the test expects two. Sonnet's build reported the dead-lettered exposure as an over-limit alert where the test expects none. Fable 5.2 also published its own events, and passed on its third attempt with the failing test's output to go on.
- `schema_drift`, Sonnet 5.5. Its own type check refused `DECIMAL(18,2)`, a type the spec names as an example. It gave the same failure twice and the repeated-failure guard stopped it.

The `streaming_serving` result said more about the harness than about the models. Dev's prompt held the spec's interface section and Ava's design, not the whole spec. Ava in turn reads Riya's requirements, not the spec. The seven events are in another section of the spec, no design carried them over, and Dev never saw them. The spec also left out the event keys and what `approval_rate`, `utilization` and `over_limit_alerts` return.

I fixed both the same day. Dev's system prompt now carries the rest of the spec verbatim, after the locked interface, and the design no longer has to be a lossless copy. Spec 7 now spells out each event's keys and the three reads. With those two changes Opus 5.5 and Sonnet 5.5 each passed `streaming_serving` on the first attempt, for $1.46 and $0.64 ([Opus record](docs/live/claude-code-claude-opus-5-5_hidden-streaming-rerun.json), [Sonnet record](docs/live/claude-code-claude-sonnet-5-5_hidden-streaming-rerun.json)). That is one run each, and two changes at once, so it does not say which change mattered more. The table above is left as measured.

This is one round per model. It shows an ordering, not a margin.

### The tests were not hidden

From the first release, the README said hidden tests graded every spec. The grading was real: the tests ran on the code, outside the model's control. But `team.py` also put the full text of each spec's tests into Dev's system prompt, under the heading "Tests this spec must pass". I found it while checking why the cheapest model had just passed a tier built to be hard.

What I did about it:

1. Dev's prompt no longer contains the tests. `--show-tests` brings the old behaviour back for test-driven runs, and every result now records `tests_visible`.
2. A unit test (`tests/test_hidden_tests.py`) runs the team and fails if a test name shows up in any Dev prompt.
3. Every earlier result is labelled as test-visible, here and in [docs/FAILURE_ANALYSIS.md](docs/FAILURE_ANALYSIS.md) and [docs/ABLATIONS.md](docs/ABLATIONS.md). Their harness findings still hold. Their pass rates say less than I claimed.

The size of the effect, on the three hard specs with Haiku 5.5: with the tests in the prompt it passed 3 of 3 on the first try. With them hidden it passed 5 of 9 on the first try.

### Random-feed tests

Example tests check the cases someone thought of. Before trusting the hard tier, I ran one model-written solution per spec against the reference on 6,500 random feeds. Two of the three matched on every feed. The third applied the currency rule to cancellations, which the spec limits to endorsements, and all five example tests had passed it.

So each hard spec now has a second hidden test. It builds 60 feeds from a fixed seed, runs the module, and compares a hash of each result with the hash the reference gives (`examples/northwind/tests/fuzz_expected.json`, written by `scripts/build_fuzz_expected.py`). The feeds stay inside what the spec defines. A hash tells Dev a result is wrong without telling it the answer: on a failure it sees the smallest wrong feed and what its own code returned.

## Earlier live runs (Dev could read the tests)

Everything in this section was recorded before the fix above. In these runs Dev's prompt contained the reference tests, so read each pass as "passed tests the coder could read". The costs and the harness lessons are unaffected.

![Live eval: 7/7 passed, $7.33](docs/img/live-results.svg)

The [run explorer](https://neo-bumblebee-ai.github.io/flowsmith/explorer/) replays these runs. Rebuild it from local traces with `uv run python scripts/build_run_explorer.py`.

All seven original specs, every role on `claude-opus-5-5`, run in parallel (`flowsmith eval --all --live --jobs 7 --grade --force`) on a development-branch commit (`ce36af8`, since squash-merged). Each spec passed on its first Dev attempt, and the reference tests (15 in total) graded every one. The record is [`docs/live/claude-code-claude-opus-5-5.json`](docs/live/claude-code-claude-opus-5-5.json). Cost is an estimate at list prices.

| Spec | Result | Tests | Cost USD | Wall time |
| --- | --- | ---: | ---: | ---: |
| staging_ingest | pass | 2/2 | 0.53 | 109s |
| conformed_dimensions | pass | 2/2 | 0.83 | 273s |
| facts_and_late_arrivals | pass | 4/4 | 1.00 | 228s |
| credit_and_snapshots | pass | 1/1 | 1.15 | 251s |
| data_quality | pass | 3/3 | 1.03 | 195s |
| operate_and_correct | pass | 2/2 | 1.31 | 368s |
| streaming_serving | pass | 1/1 | 1.47 | 391s |

The first live run passed 3/7. Every fix between that run and this one was in the harness, not the model or the tests: a budget that discarded paid work, a spec parser that dropped a locked column, and a launch gate that vetoed green builds. [docs/FAILURE_ANALYSIS.md](docs/FAILURE_ANALYSIS.md) covers each one and where the money goes. Plan review is 30% of the spend.

This is one run. It is not yet a pass@k measurement.

### Harder specs live

The three later specs (`flowsmith eval --only scd2_merge,schema_drift,cdc_dedupe --live --jobs 3 --grade --force`, same model for every role) each passed on Dev's first attempt. The record is [`docs/live/claude-code-claude-opus-5-5_harder-specs.json`](docs/live/claude-code-claude-opus-5-5_harder-specs.json). Cost is at list prices.

| Spec | Result | Tests | Cost USD | Wall time |
| --- | --- | ---: | ---: | ---: |
| scd2_merge | pass | 4/4 | 1.10 | 165s |
| schema_drift | pass | 4/4 | 1.22 | 177s |
| cdc_dedupe | pass | 3/3 | 1.13 | 137s |
| daily_load | pass | 2/2 | 1.48 | 225s |

`daily_load` was run on its own later (`--only daily_load`), also passing on Dev's first attempt; its record is [`docs/live/claude-code-claude-opus-5-5_daily-load.json`](docs/live/claude-code-claude-opus-5-5_daily-load.json). All eleven specs now pass live, 28 tests in all. The new specs cost about the same as the originals, so they are not yet hard enough to separate models. This is still one run per spec.

### Re-run against the stronger tests

After the [mutation check](#do-the-hidden-tests-catch-bugs) showed the hidden tests were too weak, I strengthened them and ran all twelve specs again (`flowsmith eval --all --live --jobs 6 --grade --force`, every role on `claude-opus-5-5`). The record is [`docs/live/claude-code-claude-opus-5-5_stronger-tests.json`](docs/live/claude-code-claude-opus-5-5_stronger-tests.json).

| Spec | Result | Dev attempts | Tests | Cost USD |
| --- | --- | ---: | ---: | ---: |
| staging_ingest | pass | 1 | 3/3 | 0.57 |
| conformed_dimensions | pass | 1 | 2/2 | 0.92 |
| facts_and_late_arrivals | pass | 3 | 9/9 | 1.35 |
| credit_and_snapshots | pass | 2 | 2/2 | 1.32 |
| data_quality | pass | 1 | 6/6 | 1.27 |
| operate_and_correct | pass | 1 | 3/3 | 1.47 |
| streaming_serving | pass | 1 | 1/1 | 1.52 |
| scd2_merge | pass | 1 | 5/5 | 1.41 |
| schema_drift | pass | 1 | 4/4 | 1.36 |
| cdc_dedupe | pass | 1 | 4/4 | 1.25 |
| daily_load | pass | 1 | 2/2 | 1.49 |
| reporting | pass | 1 | 6/6 | 1.96 |

**12/12 pass, 47 tests, $15.88 at list price.** The stricter tests changed the picture: `facts_and_late_arrivals` now needs three Dev attempts and `credit_and_snapshots` two, where every spec used to pass first time. `reporting` passed but went over its build-token budget on the way. This is one run per spec, so the attempt counts are a single sample.

### Repeat runs: pass@5 on `streaming_serving`

`streaming_serving` is the spec that needed three Dev attempts earlier, so I ran it five times, independently, with the same model and settings (`--spec streaming_serving --live --grade --force`). The record is [`docs/live/passk-streaming_serving.json`](docs/live/passk-streaming_serving.json).

| Run | Result | Dev attempts | Cost USD |
| --- | --- | ---: | ---: |
| 1 | fail | 3 (cap) | 1.70 |
| 2 | pass | 1 | 1.39 |
| 3 | pass | 1 | 1.55 |
| 4 | pass | 1 | 1.41 |
| 5 | pass | 1 | 1.44 |

Four of five passed on the first Dev attempt, and the reference test graded each of them. Run 1 first failed the interface check (wrong signatures for `over_limit_alerts` and `KafkaBroker`). Its next two attempts passed that check but failed the test: the approval-rate aggregate counted 0 decisions where 2 were expected. The five runs cost $7.50 in all. With n=5 this is a rough estimate (80%, wide error bars), not a benchmark.

**Ablation.** Moving only the plan reviewers to Haiku 5.5 cut review cost from $2.22 to $0.10, but passed 6/7: Haiku sent back 4 of 7 plans, and the Opus re-plans used up one spec's plan budget. Letting reviewer objections block only when they cite the spec, and only in round one, removed the stall: every plan was approved within two rounds, and the run cost $6.24. The one failure was a Dev bug on `streaming_serving`, the same spec that needed three Dev attempts in the previous run. A local `qwen2.5-coder:14b` reviewer approved both plans it saw and kept 2/2. See [docs/ABLATIONS.md](docs/ABLATIONS.md).

## Do the hidden tests catch bugs?

A pass only means something if the test would fail on broken code, so I checked. `scripts/mutation_check.py` plants one small bug at a time in the reference warehouse (a flipped comparison, `AND` for `OR`, an inner join for a left join, `MAX` for `SUM`) and runs the hidden tests. No model is called.

**The first run caught 249 of 350 planted bugs (71%).** That was lower than I expected. Most gaps came from sample data with one row where a rule needs two: a `SUM` over a single row cannot tell `SUM` from `MAX`. So the live passes recorded before this point were graded by weaker tests than they should have been.

**After strengthening the tests: 318 of 350 (91%). With the three hard-tier modules and their random-feed tests it was 389 of 424 (92%). New tests for `streaming.py` and `daily.py` bring it to 396 of 424 (93%).** The new tests add rows the samples lacked (a second premium in a month, a claim paid twice, an exposure exactly on its limit), check boundaries, and assert whole tables instead of single cells. Spec 5 now states the rule keys the tests rely on. What still survives is listed in [`docs/mutation.json`](docs/mutation.json): changes no caller can see, folder creation the specs do not ask for, and command-line and environment handling in `streaming.py` and `daily.py` that the specs do not describe. A test for those would grade one implementation, not the spec. The two Docker-only modules are not mutated because no hidden test imports them.

| Module | Planted bugs caught |
| --- | ---: |
| streaming.py | 22/30 |
| sqlutil.py | 3/4 |
| schema_drift.py | 10/12 |
| pipeline.py | 17/19 |
| incremental.py | 28/31 |
| daily.py | 11/12 |
| snapshots.py | 49/53 |
| reporting.py | 26/28 |
| scd2_backdated.py | 26/28 |
| facts.py | 14/15 |
| earning.py | 31/32 |
| quality.py | 59/60 |
| batch.py | 11/11 |
| cdc.py | 22/22 |
| corrections.py | 5/5 |
| dims.py | 6/6 |
| quarantine.py | 17/17 |
| scd2_merge.py | 19/19 |
| staging.py | 6/6 |
| triangle.py | 14/14 |

```bash
make mutation          # about 4 minutes, writes docs/mutation.json
```

## Project graph

`uv run python scripts/build_graph.py` builds a graph of the project from the catalog, the reference code and the committed results: spec → module → hidden test → live result, plus the import edges between modules. It calls no model. `--check` fails on wiring mistakes (a spec with no layer entry, a test no spec owns, a stale `docs/graph.json`), and `--impact warehouse/dims.py` lists everything a change would touch. The graph is also a page, [`docs/graph/index.html`](docs/graph/index.html).

## Offline eval (mock provider)

These numbers are the mock-provider run recorded in [`docs/eval-results.json`](docs/eval-results.json). CI runs `flowsmith eval --check docs/eval-results.json` and fails if they drift. Cost is 0 because the mock provider reports zero cost. A step is one model call or one MCP tool call.

| Spec | Result | Review iterations | Steps | Cost USD |
| --- | --- | ---: | ---: | ---: |
| staging_ingest | pass | 1 | 19 | 0 |
| conformed_dimensions | pass | 1 | 17 | 0 |
| facts_and_late_arrivals | pass | 2 | 24 | 0 |
| credit_and_snapshots | pass | 1 | 17 | 0 |
| data_quality | pass | 1 | 18 | 0 |
| operate_and_correct | pass | 1 | 19 | 0 |
| streaming_serving | pass | 1 | 19 | 0 |
| scd2_merge | pass | 1 | 17 | 0 |
| schema_drift | pass | 1 | 17 | 0 |
| cdc_dedupe | pass | 1 | 17 | 0 |
| daily_load | pass | 1 | 17 | 0 |
| reporting | pass | 1 | 17 | 0 |
| earned_premium | pass | 1 | 18 | 0 |
| scd2_backdated | pass | 1 | 18 | 0 |
| loss_triangle | pass | 1 | 18 | 0 |

Pass rate **15/15**. Review iterations **16** (mean 1.07). Steps **272**. Cost **0 USD**. The mock replays the reference files, so this checks that the specs, contracts, reference warehouse, and hidden tests agree. It does not measure a model.

`facts_and_late_arrivals` takes two iterations. The first attempt's `WATERMARK_OP` does not match the locked constant, so the interface check sends it back to Dev before pytest. Tess never calls a model unless `--review` is set. The second iteration uses the exclusive watermark and passes.

`flowsmith trace show` prints one line per role. Ava's line looks like `Ava (Architect): contract written, 3 functions, 2 tables, 812 tokens, $0.0011`.

## Architecture

```mermaid
flowchart TD
  spec[Spec markdown] --> riya[Riya Requirements Analyst]
  riya --> ava[Ava Architect]
  ava --> dev[Dev Data Engineer build]
  dev --> tess[Tess Code Reviewer and Tester]
  tess -->|test or contract failure| dev
  tess -->|design defect| ava
  tess -->|approved| dex[Dex Deploy/CI-CD deploy]
  dex --> leo[Leo Production Launch Lead]
  leo --> report[launch_report.md]
  dex --> gate[Human approval]
  gate --> pr[Local branch and pr.md]
  skills[SKILL.md packs] --> riya
  skills --> ava
  skills --> dev
  skills --> tess
  skills --> dex
  skills --> leo
  policy[guardrails.yaml] --> dev
  policy --> tess
  policy --> gate

  subgraph batch [Northwind batch warehouse]
    stage[Staging and schema checks]
    dims[SCD2 dimensions and credit limits]
    facts[Premium, claims, snapshots]
    dq[DQ rules, quarantine, corrections]
    stage --> dims --> facts --> dq
  end

  subgraph live [Optional Docker demo]
    producer[Synthetic producer]
    redpanda[Redpanda]
    consumer[Stream consumer]
    postgres[Postgres serving store]
    superset[Superset]
    producer --> redpanda --> consumer --> postgres --> superset
  end

  pr --> batch
  facts --> producer
```

The batch warehouse is what `flowsmith eval` builds and tests. The Docker stack is a separate demo. Stream tests use an in-memory broker; the `containers` CI job also runs the stream path on Redpanda and Postgres, then starts the whole demo stack with `make demo`.

## What the loop does

1. **Riya** writes `requirements.md`: business rules, entities, grain, SCD, data quality, SLAs, acceptance, assumptions, and open questions.
2. **Ava** reads `requirements.md`, its skill, the spec's interface contract section, the public signatures of earlier specs, which files are read-only and which it creates, and any plan feedback. It does not see the rest of the spec. It then writes `design.md` and `contract.yaml`. The contract names the modules, public functions, tables, layer flow, restart behavior, and quarantine.
3. **Dev** reads the contract and the write allowlist. Its first attempt also gets the design; a retry gets the current files and Tess's last feedback instead. Its system prompt holds the spec's interface contract section, locked, and then the rest of the spec verbatim. It does not see `requirements.md` or the test files (unless you pass `--show-tests`). From the second attempt on it sends search/replace edits to the files it already wrote. A denied write is feedback for the next iteration, not a crash.
4. **Tess** copies the hidden reference tests, checks that each contract name exists, runs pytest, and runs ruff. Dex does not start until Tess approves. A missing name or a failed test goes back to Dev, with a short summary of pytest's output for the failing tests. A contract that drops a name the spec required goes back to Ava. Both loops stay inside the iteration cap. If the cap is hit, the run stops at Tess.
5. **Dex** writes `sql/<spec>.sql` and `VERSION` for the local branch. It does not push. `pr.md` is rendered after the sequence. GitHub stays behind `--approve` and `--open-pr`.
6. **Leo** runs only after that approval. It opens a local DuckDB file under `prod/`, re-reads the synthetic source extract, and writes `launch_report.md` with go or no-go.

Each role's full output is saved under `runs/eval/<spec>/artifacts/`. A live run prints one summary line per role, then `pipeline: complete end-to-end` or `pipeline: stopped at <Role> (<reason>)`.

Failed iterations append a note to the run's `lessons.md`. The next prompt includes that note. FlowSmith does not rewrite `SKILL.md`. That promotion is a person's job. See `skills/lessons.md`.

`uv run flowsmith lessons propose runs/` groups notes that repeat across runs and prints a draft of skill-pack changes for a person to review (`--out FILE` saves it; it refuses a path under `skills/`). It edits no skill pack. A group counts as stable at 3 notes from 2 runs (`--min-notes`, `--min-runs`); an identical note in one run counts once. A repeated hidden-test failure points at the spec, not a skill pack, and the draft names the test without quoting its output, so Dev is never tuned to the hidden tests. Point it at live runs: mock-provider notes are scripted.

## Guardrails

| Guardrail | What it stops | Where it is configured |
| --- | --- | --- |
| Path allowlist | Writes outside the workspace, `..`, and paths outside `guardrails.yaml` globs | `guardrails.yaml` |
| Command allowlist | Anything other than `python -m pytest` or `python -m ruff` with safe arguments | `guardrails.yaml` |
| Secret scan | Configured patterns in a file before it is written | `guardrails.yaml` |
| Max diff size | A run whose new bytes exceed the cap | `guardrails.yaml` |
| Human approval | `--open-pr` without `--approve` | `require_human_approval` |
| Tests required | Ending the loop, or accepting a review, when pytest failed | enforced in the loop |

Every firing decision is a JSON line on stderr and a `guardrail` event in the trace, with the reason and a redacted match. Details: [docs/GUARDRAILS.md](docs/GUARDRAILS.md).

## Northwind Assurance

The warehouse in `examples/northwind` is the reference build.

- **Dimensions.** Date, country, currency, product, broker. SCD2 for policyholder, buyer (country, industry, risk grade), policy, and credit limit.
- **Facts.** Premium transactions and claim movements with surrogate lookups. Credit-limit decisions (new, increase, reduce, cancel). Monthly credit exposure (approved limit, utilized exposure, utilization, over-limit flag). Periodic policy exposure. Accumulating claim lifecycle. A loss-ratio mart.
- **Quality.** Declarative YAML rules, block versus warn, a `dq_result` table, quarantine, an outbox feedback file, and email/webhook notifiers that record a payload and do not send. Corrections re-validate, load, and write an audit row. See [docs/DATA_QUALITY.md](docs/DATA_QUALITY.md).
- **Streaming.** An in-memory broker in tests, and Redpanda and Postgres in the `containers` CI job. Optional Redpanda, Postgres, and Superset via `make demo`; Superset on the warehouse alone via `make superset`.

All names and rows are synthetic. Northwind Assurance is fictional.

### Daily load

`warehouse/daily.py` (spec 11) joins everything into one automated load. It runs the core batch, then applies whatever landed in an inbox folder: policyholder change feeds (SCD2 merge), claim CDC files, and new premium files (schema-drift gate, then an incremental batch). A blocked file goes to `rejected/`, the rest of the load still runs, and handled files move to `processed/`. Later runs keep the merged dimension history. Replaying a file changes nothing.

```bash
make daily-load        # fresh warehouse plus a sample inbox, prints what each step did
make initial-load      # the one-time history load. MODE=row or MODE=bulk (default)
```

### Reporting

`warehouse/reporting.py` (spec 12) is the layer a dashboard reads. It rebuilds four marts in one transaction: premium by month, claim status, a credit watchlist, and load health per batch. Amounts are never added across currencies. The sample files under `examples/northwind/data` are tiny on purpose: each row tests one rule. For a report worth reading, `scripts/northwind_book.py` generates a year of business from one seed (about 1,000 policies, 9,000 premium postings, 2,200 claim transactions and 7,000 monthly credit exposures, in three currencies). `scripts/build_report.py` loads the closing week through `warehouse.daily` one business day at a time, builds earned premium and the loss triangles, and writes a self-contained page, **[the warehouse report](https://neo-bumblebee-ai.github.io/flowsmith/report/)**. The page ends with reconciliations: rows delivered against rows loaded, rejected and parked, and money totals computed two independent ways. Tests fail if the committed page drifts or if any reconciliation breaks.

The reference loaders are written for clarity and work a row at a time: look up the policy, check the row, insert it. That is the right shape for a daily load of a few thousand rows and the wrong one for taking on years of history. So the first load has a switch:

```bash
cd examples/northwind
PYTHONPATH=. uv run --project ../.. python -m initial_load --mode row --demo    # the reference loaders, one row at a time
PYTHONPATH=. uv run --project ../.. python -m initial_load --mode bulk --demo   # the same rules, one join per feed
```

`initial_load/bulk.py` is set-based: each feed is joined once to the dimension versions in effect on each row's date, good rows are written in feed order, and the few bad rows go through the same reject and late-arrival functions the row loaders call. Both modes run the same seven checkpointed steps, so `warehouse.daily` carries on from either. `tests/test_initial_load.py` loads the same extracts both ways and fails if any row in any table differs, and the report page is byte for byte the same whichever mode builds it.

| Book | Rows in the four feeds | Row at a time | Bulk |
|---|---:|---:|---:|
| The report's book | 17,490 | 15.3 s | 0.25 s |
| 10 times larger | 173,859 | 169 s | 0.57 s |
| 100 times larger | 1,721,627 | not run | 2.2 s |

At the first two sizes all 33 tables were compared after both loads and no row differed.

Times are from one laptop and are a record, not a test (`scripts/bench_initial_load.py`, results in `docs/initial-load.json`). The row load was not run at the largest size.

```bash
make report            # generated book, five daily loads, then docs/report/index.html
make site              # the front page, from the committed results
```

## Superset dashboards

**[Open the live dashboard](https://northwind.tail6ad8f5.ts.net)**: read only, no login, synthetic data. It runs on my own machine, so it is offline when that machine is.

The [warehouse report](https://neo-bumblebee-ai.github.io/flowsmith/report/) is a fixed page. Superset serves the same numbers from the same warehouse, for filtering, SQL and building new charts. To run your own copy you need Docker. It makes no model calls.

```bash
make superset          # Postgres and Superset, then both are filled in
make superset-down     # stop and remove the containers
```

Open http://127.0.0.1:8088 and sign in as `admin` with `SUPERSET_ADMIN_PASSWORD` from `.env` (written with random passwords on the first run).

![Overview tab: premium, claims and loss ratio, USD selected](docs/img/superset-warehouse.png)

![Credit risk tab in dark mode](docs/img/superset-credit.png)

- **Five tabs, 41 charts.** Overview, clients and brokers, claims, credit risk, and a data trust tab that shows the reconciliations and the records held back.
- **Thirteen filters.** Currency, period, client, region, country, broker, line of business, premium size, policy status, claim status, risk grade, buyer industry and buyer. Each one applies to every chart whose table has that column.
- **Click to filter.** Click a month, bar, cell or bubble and the rest of the dashboard follows; click it again to clear. One part of a split bar filters by both the bar and the part. Superset 6.1 ignores clicks on combined charts, monthly bars, heatmaps and bubbles, so the image uses the web files of [a small fork](https://github.com/neo-bumblebee-ai/superset/blob/click-to-filter/CLICK_TO_FILTER.md) that handles them.
- **On a phone.** The same page rearranges itself: charts take the full width, number tiles stand two in a row, and a Filters button opens the filters full screen. The layout comes from the same fork ([screenshot](docs/img/superset-phone.png)).
- **Same definitions.** `deploy/superset/marts.py` publishes nine tables to Postgres at policy, claim and buyer level. Tests check their totals against `docs/report/data.json`, per currency, along with every cell of the loss triangle.
- **Dashboards as code.** `deploy/superset/*.yaml` holds the metrics, filters, charts and layout. `bootstrap.py` imports them, updates them in place when run again, and fails if a chart's query errors or returns nothing.
- **One currency at a time.** The currency filter is required and takes a single value, so the dashboard's charts never add amounts across currencies.

`make demo` adds the stream: Redpanda, a producer and a consumer, and a second dashboard, Credit Risk Live. The demo stream is seven events, so that dashboard shows the path working and little more.

**Sharing it.** `http://127.0.0.1:8090` serves the warehouse dashboard read only, without a login, and nothing else. That is the address to put behind a tunnel: see [docs/PUBLIC_DASHBOARD.md](docs/PUBLIC_DASHBOARD.md).

Every port binds to `127.0.0.1`. CI tests the tables, the bundle and the gateway's rules, then runs `make demo` in the `containers` job. The bootstrap there fails if either dashboard is missing, a chart has no data, a dashboard page does not load, or a chart of the public dashboard returns no rows to a visitor without a login, through the gateway.

Offline checks stay `uv run pytest` and `uv run flowsmith eval`.

## Live evals

`flowsmith eval` with the mock provider replays the reference files for every role. That is what CI runs. A non-mock provider calls each role. Riya, Ava, and Leo are single calls with small output caps. Dev writes the modules. Dev sees the full source of the seeded prior modules, and this spec's tests only with `--show-tests`. Tess does not call a model: the verdict comes from the contract check, pytest, and ruff, and Dev's feedback is built from the pytest output (failing test ids, the failing line, `E` lines, capped near 4k characters). Tess checks the contract names before pytest, so a missing `connect` comes back as an import error without spending a test run. `--review` adds an LLM review on a green build; its notes are advisory and cannot block.

Ava's user message is `requirements.md`. Dev's system prompt is the locked interface, the rest of the spec verbatim, the role skill and `contract.yaml`, and that prefix stays the same across retries. The user message is the design plus Tess's feedback. Cached prompt tokens are stored when the API reports them. The USD figure is an estimate priced from `src/flowsmith/pricing.toml`, the only place prices live, including cache-read and cache-write rates. Ollama costs 0.

On a retry, Dev sends search/replace edits against its current files instead of rewriting them. If an edit does not apply, none are kept and Dev is asked once for full files. A Dev reply cut off at the output limit is not written; the cut-off file is sent back instead of landing as a SyntaxError.

Live defaults, overridable with flags: 16384 completion tokens for a Dev call (`--max-output-tokens`), 100000 build tokens per spec (`[budget] build_token_budget` or `--budget-tokens`; cache reads do not count, uncached input and output do), 200000 plan tokens per spec, 3 Dev attempts per spec (`--max-dev-attempts`), 3 USD per spec at list prices (`--max-cost-usd`). A spec stops early with `repeated_failure` when two Dev attempts in a row fail the same tests with the same first assertion. Every role uses `claude-opus-5-5` through the signed-in `claude` CLI (provider `claude-code`: `claude -p` with no tools, no MCP servers, no settings, and a replaced system prompt; no API key). Each call has a 900s timeout. `--provider anthropic` calls the Messages API directly instead, with `ANTHROPIC_API_KEY` and prompt caching on the stable system prefix. At most 3 Dev calls run at once. `--dev-model` overrides Dev without editing the config. `--plan-review-provider` and `--plan-review-model` move only the four LLM plan reviewers. Plan review does not spend the build budget. Hitting a cap stops the spec with a budget stop reason before the next model call; a reply that crossed the cap is still written and tested.

```bash
# estimate the first Dev call; no API request
uv run flowsmith eval --provider claude-code --spec staging_ingest --dry-run

# all fifteen specs at once on Claude through the claude CLI, with hidden-test grades
uv run flowsmith eval --all --live --jobs 7 --grade

# the same, but with the reference tests in Dev's prompt (test-driven mode; not a blind result)
uv run flowsmith eval --all --live --jobs 7 --grade --show-tests

# only the specs that failed in the latest runs/eval results file
uv run flowsmith eval --failed --live --jobs 7 --grade

# or name them
uv run flowsmith eval --only data_quality,streaming_serving --live --jobs 7 --grade

# one spec
uv run flowsmith eval --spec staging_ingest --live

# swap Dev's model without a commit
uv run flowsmith eval --all --live --jobs 7 --grade --dev-model claude-sonnet-5-5

# compare two results files: pass rate and cost per spec, side by side
uv run flowsmith compare docs/live/claude-code-claude-opus-5-5_hidden-first12.json docs/live/claude-code-claude-sonnet-5-5_hidden-first12.json

# a passing live spec is cached by spec, tests, harness, and models; --force reruns it
uv run flowsmith eval --all --live --jobs 7 --grade --force

# optional local Ollama profile. Dev stays on Claude.
uv run flowsmith eval --spec staging_ingest --live --profile ollama

# one role can be overridden without changing the others
uv run flowsmith eval --spec staging_ingest --live --role-provider tess=ollama --role-model tess=qwen2.5-coder:14b

# local Ollama. No key. Host and model are flags.
uv run flowsmith eval --provider ollama --model llama3.2 --spec staging_ingest

# Move one role to Ollama. The others stay on Claude.
uv run flowsmith eval --spec staging_ingest --live --role-provider dev=ollama

# Grade any Dev output. Each failure is printed, and grade.txt is saved in the artifacts directory.
uv run flowsmith grade --spec staging_ingest --artifacts runs/eval/staging_ingest/artifacts/dev
```

## Autopilot

`flowsmith autopilot` runs the queue with no person between stages. The default queue is all fifteen specs and the default provider is mock. `--resume` continues from the last checkpointed stage and does not repeat that stage's model call. A hard stop writes `runs/autopilot/status.json` and `runs/autopilot/ALERT.md` and exits non-zero. It does not send mail or chat, and it does not push, open a pull request, or merge. `--open-pr` stays on `flowsmith run`.

```bash
uv run flowsmith autopilot --spec staging_ingest
uv run flowsmith autopilot                # all specs
uv run flowsmith autopilot --resume
```

```mermaid
flowchart TD
  queue[Spec queue] --> riya[Riya]
  riya --> ava[Ava]
  ava --> contract[Contract check]
  contract -->|gap| ava
  contract --> dev[Dev]
  dev --> tess[Tess]
  tess -->|soft failure| dev
  tess --> dex[Dex]
  dex --> leo[Leo]
  leo --> next[Next spec]
  tess -->|hard failure| alert[status.json and ALERT.md]
  dev -->|ceiling, timeout, or stuck| alert
```

Policies in `flowsmith.toml` under `[autopilot]`: max iterations per stage, max iterations per spec, cost ceiling per run, cost ceiling per spec, token ceiling, wall-clock timeout, and max consecutive identical failures.

The token ceiling is 200,000 for the whole run, mock provider included. The full queue on the mock provider uses about 188,000. A live run also stops at $2, or $1 on one spec, whichever limit comes first.

When a live run finishes, it overwrites `docs/eval-results-<provider>-<model>.json` with pass/fail, review iterations, steps, tokens in and out, cached tokens, cost, wall time, and the role it stopped at. A crash does not replace that file and exits non-zero with `Live eval failed:`. The file is gitignored. Measured runs worth keeping are copied to `docs/live/`; `python scripts/plot_live_results.py <file> <svg>` draws the chart.

Set `ANTHROPIC_MODEL` or pass `--model` to change the Claude model. Set `OLLAMA_HOST` (default `http://localhost:11434`) or `--ollama-host`, and `OLLAMA_MODEL` or `--model`, for Ollama. `FLOWSMITH_LIVE=1` is the opt-in for an optional test that would call a live model; CI does not set it.

## Design decisions

- **Mock is the default.** CI never calls a model. `--provider claude-code`, `anthropic`, `ollama`, or `openai` calls all six roles. `claude-code` runs the signed-in `claude` CLI and needs no key. `anthropic` needs `ANTHROPIC_API_KEY` and uses the Messages API with prompt caching on the stable system prefix. Ollama needs no key. The mock still replays the reference files, including one deliberate first-iteration bug.
- **The harness owns the tool sequence.** Each role has a skill pack, a prompt, and an artifact. The model does not choose arbitrary tools.
- **Full-file writes first, edits on retries.** Dev's first attempt writes whole files. Retries send search/replace edits that are applied all-or-nothing, then written through the same allowlist.
- **Lessons are notes.** Appending a failure to a markdown file is not training.
- **Agents cannot push.** `git push` and the GitHub API sit behind `--open-pr`, after tests and the approval gate. The token is not written into the trace.
- **One sequence, one warehouse.** Specs run in filename order on one workspace. A later spec sees the modules the earlier specs wrote. `--waves` keeps the one warehouse but runs independent specs together; a failure ends the run after its wave.
- **Stream tests do not need Docker.** Kafka and Postgres are optional imports used by `make demo`. A separate CI job, `containers`, runs the same stream path on real Redpanda and Postgres with testcontainers (`make containers`).

## Roadmap

1. Repeat the live eval to report pass@k and cost variance, then more ablations, such as Dev on Sonnet. The mock eval stays the regression.
2. Let Dev emit tool calls instead of the fixed role sequence.
3. Switch warehouse edits to reviewed diffs. Retries already send search/replace edits; the first attempt still writes whole files.
4. Done: the `containers` CI job runs the stream path on Redpanda and Postgres, not only the in-memory broker.
5. Done: that job also runs `make demo` and fails if a dashboard or chart does not load.
6. Done: `flowsmith eval --waves` runs independent specs together on one warehouse, proved on the mock provider. A live run with it is not recorded yet.
7. Started: `flowsmith lessons propose` groups repeated `lessons.md` notes and drafts skill-pack changes for review. Next: a person turns the stable ones into skill packs by hand, then by a reviewed change.
8. Publish the harness, the warehouse, and the demo stack as separate milestones once each one stays green on its own.

## Security

No secrets belong in this repo. `.env` is gitignored. `.env.example` has placeholders only. CI runs gitleaks, TruffleHog, detect-secrets, and pip-audit with `contents: read`. Third-party actions are pinned to commit SHAs. Pre-commit runs ruff, gitleaks, detect-secrets, and the usual file checks. See [SECURITY.md](SECURITY.md).

## Docs

- [Docs index](docs/README.md): every report, write-up and result file.
- [Code map](docs/CODE_MAP.md): every source file, with one line on what it is for.
- [Architecture](docs/ARCHITECTURE.md): the loop, providers, budgets, and trace format.
- [Failure analysis](docs/FAILURE_ANALYSIS.md): how 3/7 became 7/7, and where the money goes.
- [Ablations](docs/ABLATIONS.md): who should review the plan, measured.
- [Guardrails](docs/GUARDRAILS.md): what the harness allows and blocks, and why.
- [Data quality](docs/DATA_QUALITY.md): the declarative rules and the quarantine path.
- [Public dashboard](docs/PUBLIC_DASHBOARD.md): how the live dashboard is shared, and what a visitor can reach.
- [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

## Scope

This is a research harness, not a product. Most live results are one run per spec. The exceptions are the hard tier (three rounds per model) and pass@5 on `streaming_serving`; neither is a benchmark-sized sample. The warehouse is a DuckDB reference project on synthetic data. The Docker demo is a separate stack. The `containers` CI job starts Redpanda and Postgres for the stream tests, then the demo with `make demo`; it checks that the dashboards load, not how they look. The email and webhook notifiers are stubs.

## License

MIT. See [LICENSE](LICENSE). Built by [Jignesh Patel](https://github.com/neo-bumblebee-ai).
