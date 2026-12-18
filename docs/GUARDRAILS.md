# Guardrails

`guardrails.yaml` is the policy. The harness and the MCP server both load it. A decision is a small record: name, whether it fired, whether the action was allowed, and why.

Fired means the check found something or enforced a gate. An allow that simply matched the allowlist is recorded too, with `fired: false`, so a trace shows that the check ran.

## Path allowlist

Writes must resolve inside the workspace. `..`, absolute paths, and null bytes are rejected. Deny globs win over allow globs. Allow globs cover `warehouse/**/*.py`, `tests/**/*.py`, `dq/**/*.yaml`, `sql/**/*.sql`, and the role artifacts `requirements.md`, `design.md`, `contract.yaml`, `launch_report.md`, and `VERSION`.

## Command allowlist

The MCP server starts `python -m pytest`. Tess also runs `python -m ruff check` on the spec's modules, with the same argument check and a filtered environment. `curl`, a shell metacharacter, or `python -c` is rejected. The child environment keeps `PATH`, a workspace `PYTHONPATH`, and a private `HOME`. It does not receive API keys.

## Secret scan

Patterns in the policy are applied to file contents before the write. The trace stores the pattern name and a redacted match, not the raw value.

## Max diff size

Each accepted write adds its UTF-8 size to the run. Crossing `max_diff_bytes` blocks that write.

## Tests required

If pytest, ruff, or the contract check fails, Tess cannot end the loop. A model that returns `approved: true` anyway is overridden, and the override is logged. A contract that omits a name from the spec is sent back to Ava. A missing implementation name is sent back to Dev.

## Human approval

`require_human_approval: true` by default.

- Without `--approve`, `pr.md` is written with status `pending_approval`. Nothing is pushed.
- `--approve` marks the artifact ready.
- `--open-pr` without `--approve` exits 2 and does not call GitHub.
- `--open-pr` with `--approve` also needs `GITHUB_TOKEN` and `GITHUB_REPOSITORY`.

## Budgets

`max_steps`, `max_iterations`, `max_tokens`, and `max_cost_usd` stop the loop. The stop reason is `budget_steps`, `budget_iterations`, `budget_tokens`, or `budget_cost`.

## SQL tool

`query_sql` allows one read-only statement. `INSERT`, `DROP`, `COPY`, `ATTACH`, and similar verbs are rejected. Quoted paths must stay inside the workspace.
