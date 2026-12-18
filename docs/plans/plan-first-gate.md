# Plan-first gate

Status: proposal. No harness code in this change. Owner go required before implementation.

Live run at `1f1f0dc`: `staging_ingest` passed (2/2, $0.0115). The other six specs stopped at the iteration cap. Total about $0.14. Mismatches show up only after Tess rejects work, and the retry text does not name the expected signature, function, or column.

## A. Plan-first gate

New order:

1. Riya writes requirements, as today.
2. Ava writes an execution plan, not only `contract.yaml`.
3. Plan review. Riya, Dev, Tess, Dex, and Leo each return `go` or `changes: <items>`. Ava revises until all five say go, or until the plan cap. If the cap is hit, the pipeline stops and Dev does not start.
4. Dev builds only against the approved plan. Tess checks the code against that plan.
5. Dex, then Leo, as today.

### Plan schema

`ExecutionPlan` in `src/flowsmith/models.py`. Ava's `DesignDoc.contract_yaml` stays the machine section so the mock contract still parses.

| Field | Contents |
| --- | --- |
| `modules` | Path, public names, and exact signatures for files this spec creates. |
| `dependencies` | Read-only signatures from earlier specs. Not write targets. Includes `stage_all(con, data_dir: Path) -> dict[str, int]`. |
| `tables` | Name and columns taken from the spec. |
| `build_order` | Modules in the order Dev should write them. |
| `test_approach` | What Tess will import and which behaviors the spec states. No hidden-test source and no expected numeric results. |
| `deploy` | Branch, version, local DDL note. |
| `launch` | Idempotent re-run, no network, go / no-go inputs. |

A signature is the spec bullet: name, parameters, defaults, return type. Prior-spec signatures are copied from those specs' interface sections, not from the test files.

### Sign-off record

`PlanSignoff`: `round`, `role`, `verdict` (`go` or `changes`), `items` (list of findings).

Logged in three places:

- stdout, one line per reviewer, then one summary line
- `trace.jsonl` event `plan_signoff`
- `runs/eval/<spec>/artifacts/plan/plan.yaml` and `artifacts/plan/signoffs.jsonl`

Example lines:

```text
Riya (Requirements Analyst, ollama/qwen2.5-coder:14b): plan go, 0 tokens, $0.0000
Tess (Code Reviewer and Tester, deterministic/plan-check): plan changes: missing fn build_snapshots, sig mismatch stage_all, 0 tokens, $0.0000
plan approved: 5/5 go after 2 rounds
```

Short code-check line, same shape as the ruff line:

```text
sent back to Dev, contract failed: missing fn X, sig mismatch Y
```

Each item is specific: `missing fn warehouse.snapshots.build_snapshots`, `sig mismatch stage_all: expected (con, data_dir: Path) -> dict[str, int]; actual (con)`, `missing table fact_premium column posted_at`, `pytest tests/test_facts.py::test_name: AssertionError: ...`.

### Who says go

| Role | Question | How |
| --- | --- | --- |
| Riya | Does the plan cover the requirements? | Live: Ollama. Mock: deterministic overlap with the requirements doc. |
| Dev | Are the signatures buildable, and are dependency files marked read-only? | Live: Ollama. Mock: paths are on the write allowlist and dependencies are not in `modules`. |
| Tess | Does it pass the contract check before any code? | Always deterministic. No model call. |
| Dex | Is the deploy section present? | Live: Ollama. Mock: branch and version are filled. |
| Leo | Is launch idempotent and offline? | Live: Ollama. Mock: launch section names a re-run and no network. |

Tess's deterministic check runs in round 1, before any reviewer model call. A failed check is a `changes` sign-off from Tess. The other four are not asked to rubber-stamp a plan that already fails that check.

### Caps and cost

- New `plan_max_rounds` default **2**, in `guardrails.yaml` and `flowsmith.toml` `[autopilot]`. Separate from `max_iterations: 3`.
- Plan rounds do not consume the code iteration cap.
- Cap hit: stop reason `plan_iterations`, role Ava, log `pipeline: stopped at Ava (plan cap)`. Dev, Dex, and Leo do not start.
- Live reviewers are Ollama `qwen2.5-coder:14b`, about $0. Ava's revision is Ollama too. Claude is only Dev, and only after `5/5 go`.
- Mock path does **not** call `_complete` for the five sign-offs. Same pattern as today's `_emit_contract_check`: printed, traced, zero tokens, not a budget step. `docs/eval-results.json` stays 7/7, 8 iterations, 143 steps, cost 0. The facts watermark bug still takes the second code iteration after the plan is approved.

### Code check after the plan

Tess compares Dev's files to the approved plan:

- import each planned module
- `inspect.signature` against the plan (parameter names and defaults; annotation text is normalized)
- tables and columns named in the plan
- pytest output keeps the failing node id and the `E` line, including collection `ERROR tests/test_facts.py`

Rejections cite the plan item. They do not say only `contract check failed`.

### `stage_all` signature to lock

Checked-in tests call `stage_all(con, data_dir)`, not `stage_all()`. The live error `missing 1 required positional argument: 'data_dir'` means the call passed too few arguments. The plan locks the spec signature `stage_all(con, data_dir: Path) -> dict[str, int]` as a dependency. Do not add a default that hides a one-argument call.

## B. How the six failures move

| Spec | What happened | Under this gate |
| --- | --- | --- |
| `conformed_dimensions` | Generated code did not accept the `data_dir` argument the call passed. | Dependency signature is on the plan before Dev starts. A one-argument `stage_all` is a sig mismatch with expected vs actual. |
| `credit_and_snapshots`, `data_quality` | Ava's contract failed 3 times, identical output, Dev never ran. | Tess's plan check lists the missing function or signature. Ava revises the plan only. After 2 rounds the run stops with that list. Dev is not called. The spec interface is in Ava's prompt on every round, including prior-module signatures. |
| `facts_and_late_arrivals`, `streaming_serving` | Dev failed the contract check 3 times. Grade errored at collection (`test_facts.py`, `test_incremental.py`, `test_streaming.py`). | The plan must name every public function those tests import (`load_premiums`, `WATERMARK_OP`, `FakeBroker`, `publish_demo`, and the rest of the spec). Dev starts only after that plan is approved. A collection error comes back as `missing fn` or the import line, plus `ERROR tests/test_....py`. |
| `operate_and_correct` | First rejection cut the table count from 6 to 1. Then Dev failed pytest and collection (`test_e2e.py`). | Spec tables are required. Dropping one is `missing table`, not a way to pass. `run_batch`'s full signature stays on the plan. |
| Dex label | Log says `Dex (Data Engineer, ...)`. | `PERSONAS["dex"]` becomes `("Dex", "Deploy/CI-CD")`. Skill description matches. No step-count change. |
| Vague contract feedback | Retry text does not name expected vs actual. | Shared finding formatter used by the plan check and the code check. |

The current `design_gaps` check is part of the problem. It flags a module or table as "outside this spec" and does not compare signatures. Ava then deletes tables to get past the note. The new check requires spec tables and columns, treats earlier modules as dependencies, and still rejects invented tables such as `fact_extra_0`.

## C. Implementation checklist

One commit after go. No secrets. API keys come only from environment variables.

1. **Checker, no pipeline change.** Add signature, table, and column comparison next to `design_gaps` / `missing_contract_names` in `src/flowsmith/live.py`. Findings use expected vs actual. Unit tests in `tests/test_plan_gate.py`: missing function, sig mismatch, missing column, invented table still fails, reference `contract_yaml()` for all 7 specs still passes.
2. **Schema and Ava's prompt.** `ExecutionPlan` on `DesignDoc` with defaults so old mock JSON still parses. `ava_prompt` in `src/flowsmith/roles.py` includes this spec's interface and prior specs' public signatures. `skills/ava/SKILL.md` says the plan is the artifact.
3. **Plan round.** `src/flowsmith/team.py` runs sign-offs after Ava and before Dev. `plan_max_rounds` in `guardrails.yaml`, `flowsmith.toml`, and `src/flowsmith/autopilot.py` (new stage `plan`). Cap stops the spec before Dev. Mock sign-offs do not call `_complete`.
4. **Code check.** After Dev, Tess cites plan items. Pytest feedback to Dev includes the test node id and the error line. Collection errors are not swallowed by the contract blob.
5. **Dex title.** `src/flowsmith/roles.py` and `skills/dex/SKILL.md`. Assert the log line contains `Deploy/CI-CD`.
6. **Verify.** `ruff check`, `ruff format --check`, `pytest`, `flowsmith eval --check docs/eval-results.json` must print `pass 7/7  iterations 8  steps 143  cost_usd 0.0`. Push to PR #1 and wait for Python 3.12, 3.14, and secrets.
7. **One live re-run on the Mac mini**, after CI is green. `flowsmith eval --live`. Confirm `plan approved: 5/5` before any Dev line, and that a plan cap does not call Dev.

Files: `models.py`, `live.py`, `roles.py`, `team.py`, `autopilot.py`, `providers.py` (only if the mock plan needs an explicit field), `guardrails.yaml`, `flowsmith.toml`, `skills/ava/SKILL.md`, `skills/dex/SKILL.md`, `tests/test_plan_gate.py`.

Awaiting owner go before implementation.
