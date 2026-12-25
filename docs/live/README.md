<!-- Built by scripts/build_maps.py. Do not edit by hand. -->
# Live run records

One file per live run, as the harness wrote it: per spec the result, attempts, tokens, cost, time and the role it stopped at. Costs are at list price. The [README](../../README.md#live-results-with-hidden-tests) says what the numbers mean, and the [run explorer](https://neo-bumblebee-ai.github.io/flowsmith/explorer/) replays many of the runs.

## Tests hidden from the coder

These are the results to quote.

| Run | Model | Passed | First try | Cost | File |
| --- | --- | ---: | ---: | ---: | --- |
| First twelve specs | `claude-fable-5-2` | 12/12 | 7 | $32.06 | [record](claude-code-claude-fable-5-2_hidden-first12.json) |
| All fifteen specs | `claude-haiku-5-5` | 9/15 | 4 | $0.73 | [record](claude-code-claude-haiku-5-5_hidden-all.json) |
| `facts_and_late_arrivals` again, after its spec was fixed | `claude-haiku-5-5` | 1/1 | 0 | $0.04 | [record](claude-code-claude-haiku-5-5_hidden-facts-rerun.json) |
| First twelve specs | `claude-opus-5-5` | 11/12 | 7 | $15.52 | [record](claude-code-claude-opus-5-5_hidden-first12.json) |
| `streaming_serving` again, after Dev was given the whole spec | `claude-opus-5-5` | 1/1 | 1 | $1.46 | [record](claude-code-claude-opus-5-5_hidden-streaming-rerun.json) |
| First twelve specs | `claude-sonnet-5-5` | 10/12 | 6 | $6.97 | [record](claude-code-claude-sonnet-5-5_hidden-first12.json) |
| `streaming_serving` again, after Dev was given the whole spec | `claude-sonnet-5-5` | 1/1 | 1 | $0.64 | [record](claude-code-claude-sonnet-5-5_hidden-streaming-rerun.json) |
| Hard tier, three rounds per model: round 1 | `claude-haiku-5-5` | 3/3 | 2 | $0.20 | [record](hard-tier/claude-haiku-5-5_r1.json) |
| Hard tier, three rounds per model: round 2 | `claude-haiku-5-5` | 2/3 | 2 | $0.22 | [record](hard-tier/claude-haiku-5-5_r2.json) |
| Hard tier, three rounds per model: round 3 | `claude-haiku-5-5` | 2/3 | 1 | $0.19 | [record](hard-tier/claude-haiku-5-5_r3.json) |
| Hard tier, three rounds per model: round 1 | `claude-opus-5-5` | 3/3 | 3 | $4.84 | [record](hard-tier/claude-opus-5-5_r1.json) |
| Hard tier, three rounds per model: round 2 | `claude-opus-5-5` | 3/3 | 3 | $5.07 | [record](hard-tier/claude-opus-5-5_r2.json) |
| Hard tier, three rounds per model: round 3 | `claude-opus-5-5` | 3/3 | 3 | $4.81 | [record](hard-tier/claude-opus-5-5_r3.json) |
| Hard tier, three rounds per model: round 1 | `claude-sonnet-5-5` | 3/3 | 2 | $2.24 | [record](hard-tier/claude-sonnet-5-5_r1.json) |
| Hard tier, three rounds per model: round 2 | `claude-sonnet-5-5` | 3/3 | 2 | $1.56 | [record](hard-tier/claude-sonnet-5-5_r2.json) |
| Hard tier, three rounds per model: round 3 | `claude-sonnet-5-5` | 3/3 | 2 | $1.70 | [record](hard-tier/claude-sonnet-5-5_r3.json) |

## Tests visible to the coder

Recorded before I found that the coder's prompt contained the tests ([what happened](../../README.md#the-tests-were-not-hidden)). The costs and harness lessons hold; the pass rates say less.

| Run | Model | Passed | First try | Cost | File |
| --- | --- | ---: | ---: | ---: | --- |
| The seven original specs | `claude-opus-5-5` | 7/7 | 7 | $7.33 | [record](claude-code-claude-opus-5-5.json) |
| `daily_load` alone | `claude-opus-5-5` | 1/1 | 1 | $1.48 | [record](claude-code-claude-opus-5-5_daily-load.json) |
| Three harder specs | `claude-opus-5-5` | 3/3 | 3 | $3.45 | [record](claude-code-claude-opus-5-5_harder-specs.json) |
| Ablation: Haiku 5.5 reviews the plans | `claude-opus-5-5` | 6/7 | 5 | $5.91 | [record](claude-code-claude-opus-5-5_plan-review-claude-haiku-5-5.json) |
| Ablation: Haiku 5.5 reviews, objections must cite the spec | `claude-opus-5-5` | 6/7 | 5 | $6.24 | [record](claude-code-claude-opus-5-5_plan-review-claude-haiku-5-5_grounded.json) |
| Ablation: a local model reviews the plans | `claude-opus-5-5` | 2/2 | 2 | $1.21 | [record](claude-code-claude-opus-5-5_plan-review-ollama-qwen2.5-coder-14b.json) |
| Twelve specs, against strengthened tests | `claude-opus-5-5` | 12/12 | 10 | $15.88 | [record](claude-code-claude-opus-5-5_stronger-tests.json) |

The same spec run 5 times, 4 passed: [`passk-streaming_serving.json`](passk-streaming_serving.json).
