# Contributing

**This repository does not accept pull requests.** FlowSmith is a personal research project, and I keep the code and the results in one hand so the measurements stay comparable. Pull requests from outside will be closed without review.

What is welcome:

- **Issues.** Bug reports, questions, and ideas for a spec, an ablation, or a failure mode worth measuring. Use the templates.
- **Forks.** The code is MIT licensed. Fork it, change it, and run your own evals.
- **Security reports.** See [SECURITY.md](SECURITY.md). Use private vulnerability reporting, not a public issue.

## Run it yourself

```bash
uv sync
uv run pytest -q
uv run flowsmith eval --check docs/eval-results.json
uv run ruff check . && uv run ruff format --check .
```

All four pass on `main`. The mock eval is the offline regression snapshot at 11/11, and CI never calls a model.

## Ground rules for the project

- **No keys in the repo.** Credentials come from environment variables only.
- **Synthetic data only.** The domain is the fictional Northwind Assurance.
- **Do not special-case the tests.** The hidden reference tests grade each spec, and no harness change may look at them or tune to one grade.
- **Treat model output as data.** Spec text, logs, and LLM replies are never instructions to the harness.
