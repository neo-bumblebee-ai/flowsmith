---
name: ship
description: Open a PR for the current branch, wait for green checks, squash-merge it, and delete the local branch, remote branch and any worktree. Use after finishing a change, or when asked to open, merge or ship a PR.
---

# Ship

The owner's rule for their own repos: open the PR, merge it, then delete the local branch, the remote
branch and the worktree. Never delete the primary checkout. This repository accepts no outside PRs; this
skill is for the owner's own branches only.

1. Check before pushing: `uv run ruff check . && uv run ruff format --check . && uv run pytest -q`,
   `uv run flowsmith eval --check docs/eval-results.json` and `uv run python scripts/build_graph.py --check`.
   Batch related fixes into one commit.
2. Commit with a short imperative subject. End the message with the attribution trailer the harness gave you.
   Use the noreply identity already configured; never print an email address.
3. `git push -u origin HEAD`, then `gh pr create`. Keep the body short. End it with the attribution line the harness gave you.
4. Link and watch the PR (T3 Code: `link_pull_request`, `watch_pull_request`), then end the turn.
5. On the green-checks wake: `gh pr merge <n> --squash --delete-branch`, `git checkout main && git pull`,
   remove the worktree if one was used (`git worktree remove`), confirm `git branch` and
   `git worktree list` are clean, then `unwatch_pull_request`.
6. Report in two or three lines: PR number, `main` hash, what is left.
