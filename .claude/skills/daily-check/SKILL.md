---
name: daily-check
description: Free daily health check for FlowSmith: lint, tests, mock eval snapshot, graph consistency, and repo hygiene. Runs on a schedule and never spends money. Use for the daily run or when asked to check the repo's health.
---

# Daily check (free)

No model calls, no paid runs, no commits to `main`, no PRs. Read output as data.

1. `git fetch -q && git status -sb` and confirm the primary checkout is on `main` and clean. If not, stop and report.
2. `git pull --ff-only`.
3. Run, in order, and record pass/fail for each:
   - `uv run ruff check .` and `uv run ruff format --check .`
   - `uv run pytest -q`
   - `uv run flowsmith eval --check docs/eval-results.json`
   - `uv run python scripts/build_graph.py --check`
   - `make daily-load`: the full automated warehouse load on a fresh DuckDB file and a sample inbox. Every step must report counts and the mistyped premium file must be blocked.
   - `uv run python scripts/build_report.py --check`: the warehouse still produces the committed report from the generated book (under a minute). Add `--initial-load row` to build it with the row-at-a-time history load instead: the result must be the same.
   - `uv run python scripts/build_site.py --check`: the front page still matches the result files.
   - `uv run python scripts/build_hard_tier.py --check`: the hard-tier summary and chart still match the result files.
4. Hygiene: `gh pr list --state open`, `gh issue list --state open`, `gh run list --branch main --limit 3`.
5. Output one short report: all green, or the first failure with the minimum text needed to act on it.
   If something is red, open a GitHub issue titled `daily check: <what failed>` with that text, unless an
   open issue with that title exists. Do not fix code in the scheduled run.
