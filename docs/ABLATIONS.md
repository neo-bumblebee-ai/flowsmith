# Ablation: who should review the plan?

In the 7/7 baseline run, four LLM plan reviewers (Riya, Dev, Dex, Leo) cost **$2.22, 30% of the run**. They approved every plan in the first round. This ablation asks whether a cheaper reviewer keeps the pass rate and cuts the cost.

`--plan-review-provider` / `--plan-review-model` send only the plan sign-offs to another model. Each role's other work stays on Claude Opus 5.5. The deterministic Tess plan check and the hidden reference tests are unchanged.

## Results

| Plan reviewers | Specs | Pass | Plans sent back | Review cost | Total cost | Record |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Opus 5.5 (baseline, `ce36af8`) | 7 | **7/7** | 0 of 7 | $2.22 | $7.33 | [json](live/claude-code-claude-opus-5-5.json) |
| Haiku 5.5 (`bb7015c`) | 7 | 6/7 | 4 of 7 | $0.10 | $5.91 | [json](live/claude-code-claude-opus-5-5_plan-review-claude-haiku-5-5.json) |
| qwen2.5-coder:14b, local (`bb7015c`) | 2 | 2/2 | 0 of 2 | $0.00 | $1.21 (baseline on the same 2: $1.56) | [json](live/claude-code-claude-opus-5-5_plan-review-ollama-qwen2.5-coder-14b.json) |

Costs are estimates at list prices. The local run used a Mac mini (M4, 24 GB) through Ollama.

## What happened

**Haiku was cheaper per call and more critical.** Its reviews cost about $0.002 each, against about $0.08 on Opus. It sent back 4 of 7 plans. Some objections were real: on `data_quality` it noticed the plan had no entry for `dq/rules.yaml`, which the spec says to add. Others were small, such as a missing one-line commit summary in the deploy block.

**A cheap reviewer's objection is paid for by the expensive author.** Every "changes" verdict makes Ava rewrite the design and contract on Opus. Ava's calls went from 7 ($1.52) to 11 ($2.53). The reviewers saved $2.12, but $1.01 of that went straight back into re-planning. On `data_quality`, three rounds used up the 200,000-token plan budget and the spec stopped before Dev wrote any code. That is the one failure.

**The local model approved everything.** Qwen said go on both plans in the first round, which is the same outcome Opus reached. Both specs passed, and the run cost 22% less than the baseline on those specs. Each review took 1–2 minutes on the M4, so the run took about twice as long. A reviewer that always says go matches the baseline here because the baseline reviewers also always said go.

## Takeaways

1. **On these specs, the LLM plan reviewers did not change the outcome.** Opus and Qwen approved every plan. The deterministic contract check and the hidden tests did the gating.
2. **A stricter reviewer is not free, even when its calls are cheap.** The cost moves to whoever has to answer the objection. Any reviewer swap needs to be measured on total cost and pass rate, not on review cost alone.
3. **Next experiment:** keep Haiku, but let only objections that cite the spec or the locked interface block a plan, and keep style notes as advisory. That keeps the real catches and drops the re-plan loops.

## Caveats

These are single runs. The local result covers two specs. None of this is a pass@k measurement, and the differences are small enough that run-to-run variance could move them.
