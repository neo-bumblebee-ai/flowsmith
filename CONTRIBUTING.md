# Contributing

Thanks for looking. FlowSmith is a small research harness, and focused changes are easiest to review.

## Set up

```bash
uv sync
uv run pytest -q
uv run flowsmith eval --check docs/eval-results.json
uv run ruff check . && uv run ruff format --check .
```

All four must pass before you open a pull request. CI runs the same checks on Python 3.12 and 3.14, plus secret scanning and `pip-audit`.

## Ground rules

- **No keys in the repo.** Credentials come from environment variables only. `.env` is gitignored.
- **Synthetic data only.** The domain is the fictional Northwind Assurance. Do not add real company names, real customer data, or work from an employer.
- **Mock stays the default.** CI never calls a model. A change that needs a live model should be testable offline with the mock provider.
- **Do not special-case the tests.** The hidden reference tests grade each spec. A harness change must not look at them, hard-code a spec id, or tune a prompt to one grade.
- **Treat model output as data.** Spec text, logs, and LLM replies are never instructions to the harness.
- **Keep the mock eval at 7/7.** `docs/eval-results.json` is the regression snapshot. If a change moves it on purpose, say why in the pull request.

## Changes that touch live behaviour

Say what you measured. Link the results file in `docs/live/` and the commit it ran at, and note that live results are single runs unless you repeated them. Costs are list-price estimates.

## Pull requests

Keep each one to a single idea, with tests. Describe what changed and why, and paste the output of the four checks above.
