.PHONY: install lint test eval graph daily-load initial-load report site mutation hard-tier fuzz-expected offline demo

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

test:
	uv run pytest

eval:
	uv run flowsmith eval --check docs/eval-results.json

graph:
	uv run python scripts/build_graph.py --check

daily-load:
	cd examples/northwind && PYTHONPATH=. uv run --project ../.. python -m warehouse.daily --demo

MODE ?= bulk
initial-load:
	cd examples/northwind && PYTHONPATH=. uv run --project ../.. python -m initial_load --mode $(MODE) --demo

report:
	uv run python scripts/build_report.py

site:
	uv run python scripts/build_site.py

mutation:
	uv run python scripts/mutation_check.py

hard-tier:
	uv run python scripts/build_hard_tier.py

fuzz-expected:
	uv run python scripts/build_fuzz_expected.py

offline: eval

demo:
	test -f .env || (echo "Copy .env.example to .env and set the local placeholders." && exit 1)
	docker compose --env-file .env -f deploy/docker-compose.yml up --build -d
	@echo "Superset: http://127.0.0.1:8088"
	@echo "Bootstrap: uv run python deploy/superset/bootstrap.py"
