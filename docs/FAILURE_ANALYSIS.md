# Failure analysis: from 3/7 to 7/7

FlowSmith's first live run on Claude Opus 5.5 passed 3 of 7 specs. Four runs later it passed 7 of 7, every spec on the first Dev attempt, for $7.33 at list prices. The model did not change between those runs, and no prompt was tuned against the hidden tests. Each fix was in the harness.

> **Correction, December 2026.** In every run described here, Dev's prompt contained the full text of the reference tests. I had called them hidden, and for Dev they were not. The harness now hides them unless `--show-tests` is passed. The harness findings below stand, but read each pass as "passed tests the coder could read". Results with hidden tests are in the [README](../README.md#live-results-with-hidden-tests).

This note records what broke, how I found it, and what each failure says about agent harness design.

> Commit hashes in this note, in the results JSON files, and in the Run Explorer are from the development branches. They were squash-merged, so those hashes are not on `main`. The JSON files in `docs/live/` are the records.

## Timeline

| Run | Commit | Scope | Result | Cost (list) | What stopped the failures |
| --- | --- | --- | --- | ---: | --- |
| 1 | 816d4b9 | all 7 | 3/7 | $7.51 | `budget_cost`: 4 specs hit the $1 cap before Dev's code was tested |
| 2 | 1593a48 | 4 failed | 3/4 | $5.85 | `budget_tokens`: plan review rejected `facts_and_late_arrivals` 3 rounds running |
| 3 | 970d157 | 1 failed | 1/1 | $1.13 | passed, but Leo said no-go on a green build |
| 4 | ce36af8 | all 7, `--force` | **7/7** | **$7.33** | none |

The results file for run 4 is [docs/live/claude-code-claude-opus-5-5.json](live/claude-code-claude-opus-5-5.json).

## 1. The budget killed paid work before it was graded

**Symptom.** In run 1, four specs stopped at Dev with `cost budget 1.0 is exhausted` and `0 passed, 0 failed`. Each had already spent $1.01–$1.41.

**Cause.** `Budget.charge()` raised as soon as a reply pushed spend over the cap. The reply that crossed the line was Dev's code, which had been paid for and was never written to disk or tested. The cap was also too low: planning alone (Riya, Ava, four plan reviewers) costs $0.37–$0.76 per spec on Opus, so $1 left room for one Dev call on small specs and none on large ones.

**Fix.** `charge()` now only records spend. `begin_step(model_call=True)` checks the caps before the *next* model call. A reply that crosses the cap is still written and tested; the run stops only if it needs another call. The per-spec cap went to $3.

**Lesson.** Check the budget before you spend, never after. Raising after the money is gone turns a cost control into a way to waste money. A test pins this: `test_a_paid_reply_is_still_written_and_tested_after_the_cap`.

## 2. A parser bug made a reviewer reject a correct plan

**Symptom.** In run 2, `facts_and_late_arrivals` used 200,000 plan tokens without reaching Dev. Riya rejected the plan three rounds in a row.

**Cause.** `interface_tables()` extracts the locked table and column names from the spec. It skipped any backticked name that looked like a table, and `batch_id` looked like one. So the locked interface for `error_reject` and `late_arriving` lost `batch_id`. Ava's contract (correctly) included it, the deterministic check said the contract did not match the lock, and Riya kept asking for a fix that could not satisfy both.

**Fix.** Every backticked name after a `columns:` marker is a column. Elsewhere, names with a column suffix (`_id`, `_ts`, `_at`, `_key`, `_sk`, `_date`, `_time`, `_count`, `_status`) are never treated as tables. A diff of the extracted interface across all 7 specs showed `batch_id` was the only change.

**Lesson.** When an LLM reviewer loops, check the deterministic input it is reviewing against first. The model was right three times; the harness was feeding it a wrong spec extract. Loops between agents are often a symptom of one bad fact that both sides are stuck reconciling.

## 3. The launch agent vetoed builds its own evidence supported

**Symptom.** In runs 2 and 3, Leo returned no-go on `data_quality`, `operate_and_correct`, and `facts_and_late_arrivals`. All three passed every hidden test.

**Cause.** Leo's evidence block ended with `Skills: (not run)` for every spec except `staging_ingest`. The catalog skills apply only to that spec, so not running them elsewhere is correct. Leo read the line as a missing check and blocked the launch.

**Fix.** The go/no-go decision now follows the harness evidence: Tess's tests passed, the prod DuckDB file opened, and a re-read of the source matched. If those hold and Leo still says no-go, the decision is go and Leo's concern is kept in the checklist as an advisory. The evidence text also says plainly that catalog skills run only for `staging_ingest`.

**Lesson.** Give an LLM gate authority only over what it can verify better than code. Leo cannot see anything the harness has not already checked, so its no-go was noise. Ambiguous evidence text is a prompt bug: "not run" without "and not needed" reads as a failure.

## 4. Tests that touched real resources

Two test-hygiene bugs surfaced while fixing the above:

- A test spawned the real `claude` CLI with a fake `ANTHROPIC_API_KEY` in the environment, and got a 401. The provider now strips API keys from the child environment, and an autouse fixture blocks the real CLI in all tests.
- Live-team tests wrote to and deleted the real `docs/` results file, losing run 1's JSON (the numbers survived in the log). Results now go to `FLOWSMITH_RESULTS_DIR`, which tests point at a temp dir.

**Lesson.** An agent harness touches the network, the filesystem, and paid APIs. Make every one of those an injectable boundary, and make the test suite fail closed when one is not injected.

## Where the money goes

Cost by role in run 4 (list price, all 7 specs):

| Role | Calls | Cost | Share |
| --- | ---: | ---: | ---: |
| Dev (code + plan review) | 14 | $3.51 | 48% |
| Ava (design + contract) | 7 | $1.52 | 21% |
| Riya (requirements + plan review) | 14 | $0.98 | 13% |
| Dex | 14 | $0.67 | 9% |
| Leo | 14 | $0.66 | 9% |
| Tess (deterministic) | 14 | $0.00 | 0% |

Plan review alone, four LLM reviewers per spec, cost **$2.22, 30% of the run**, and approved every plan in round one. Dev's code-writing calls cost $2.95. That made plan review the first thing to measure. The results are in [ABLATIONS.md](ABLATIONS.md).

## What did not change

- Same model (`claude-opus-5-5`) for every role in every run.
- No edits to hidden tests or grades, and no special cases for any spec.
- The mock eval stayed at 7/7 (8 review iterations, 133 steps) and `pytest` stayed green before each paid run.
