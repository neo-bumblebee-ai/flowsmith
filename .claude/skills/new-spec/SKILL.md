---
name: new-spec
description: Add a new FlowSmith spec end to end (spec markdown, reference module, hidden tests, sample data, catalog and layer wiring, mock snapshot). Use when asked to add, create or scaffold a spec or a harder scenario.
---

# Add a FlowSmith spec

Read the graph first: `uv run python scripts/build_graph.py --impact <nearest existing spec>`, and open the
most similar spec in `specs/` as the template. Data is synthetic and the domain is the fictional Northwind
Assurance. Never use real company names.

1. **Spec** `specs/NN_<id>.md`: goal, interface contract, acceptance criteria, locked decisions.
   - Backticked bullets in the contract that are not followed by `(` are read as importable public names,
     unless they start with a table prefix (`stg_ dim_ fact_ mart_ serve_ error_ late_ dq_ batch_ load_ correction_`).
     Name new tables with those prefixes, and word non-function bullets so they do not start with a bare backtick.
2. **Reference module** `examples/northwind/warehouse/<module>.py`, matching the contract exactly.
3. **Hidden tests** `examples/northwind/tests/test_<module>.py`. Grade behaviour, never special-case.
   Dev never sees these tests, so the spec alone must fix everything a test asserts. If a test relies on a name,
   a type or a rule, the spec states it.
4. **Sample data** in `examples/northwind/data/` if needed.
5. **Wiring**: a `Scenario` in `src/flowsmith/catalog.py` and an entry in `_LAYERS` in `src/flowsmith/roles.py`.
6. **Regenerate**: `uv run flowsmith eval --snapshot docs/eval-results.json`, then
   `uv run python scripts/build_graph.py`.
7. **Verify**: `uv run ruff check . && uv run ruff format --check . && uv run pytest -q`
   and `uv run flowsmith eval --check docs/eval-results.json` and `uv run python scripts/build_graph.py --check`.
8. Update the spec counts in `README.md`, `docs/ARCHITECTURE.md` and `CONTRIBUTING.md`, and add a CHANGELOG line.
9. Do not run it live. A paid run is the `live-eval` skill and needs the owner's yes.

Finish with the `ship` skill.
