# Security

FlowSmith is a demonstration harness. Report a vulnerability privately. Do not open a public issue that includes exploit detail.

## Reporting

Use GitHub's private vulnerability reporting (the Security tab, then Report a vulnerability). Include the version, the file, and a short description. Please allow time to reproduce before any public write-up.

## What this repository promises

- No committed credentials. `.env` is gitignored. `.env.example` contains placeholders (`replace-me`) for a local demo only.
- Configuration is read from the environment. Live model calls need `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`. GitHub publishing needs `GITHUB_TOKEN` and `GITHUB_REPOSITORY`. None of those are given default values in code.
- Docker services bind to `127.0.0.1`. `SUPERSET_SECRET_KEY` and the local database password come from `.env`. The compose file references the variables and does not embed them.
- Visitors reach Superset only through `deploy/gateway`, which allows one read-only dashboard and hides login and admin. Superset reads Postgres as `bi_reader`, which cannot write. See [docs/PUBLIC_DASHBOARD.md](docs/PUBLIC_DASHBOARD.md).
- CI uses `permissions: contents: read` on the test job. The secrets job also has `pull-requests: read`, because the gitleaks action lists commits on a pull request. It does not grant write. Actions are pinned to commit SHAs. There is no `pull_request_target` and no secrets. The eval uses the mock provider. pip-audit scans the locked requirements export, not the runner image. A uv environment has no `pip`, so the audit does not use that virtualenv.
- Pre-commit runs ruff, gitleaks, detect-secrets, and basic file hygiene. CI runs gitleaks, TruffleHog, detect-secrets, and pip-audit.
- The secret scanner inside a FlowSmith run redacts matches in the trace.

## What it does not promise

- The email and webhook notifiers are stubs. They are not a secure notification product.
- The local demo password is whatever you put in `.env`. The example file is a placeholder, not a shared secret.
- pip-audit and the secret scanners can miss issues. A clean scan is not a penetration test.
