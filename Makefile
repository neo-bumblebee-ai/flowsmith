.PHONY: install lint test eval graph maps daily-load initial-load report site mutation hard-tier fuzz-expected offline containers demo superset superset-down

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

maps:
	uv run python scripts/build_maps.py

mutation:
	uv run python scripts/mutation_check.py

hard-tier:
	uv run python scripts/build_hard_tier.py

fuzz-expected:
	uv run python scripts/build_fuzz_expected.py

offline: eval

DOCKER_COMPOSE ?= $(shell docker compose version >/dev/null 2>&1 && echo docker compose || echo docker-compose)
COMPOSE = $(DOCKER_COMPOSE) --env-file .env -f deploy/docker-compose.yml
BOOTSTRAP = uv run --extra stream --env-file .env python deploy/superset/bootstrap.py $(BOOTSTRAP_ARGS)

superset:
	uv run python deploy/make_env.py
	$(COMPOSE) up --build -d --wait postgres superset gateway
	$(COMPOSE) restart gateway  # it reads its template only when it starts
	$(BOOTSTRAP)

superset-down:
	$(COMPOSE) down

containers:
	uv sync --extra stream --group containers
	FLOWSMITH_CONTAINERS=1 uv run pytest -m containers -rs

# docker wait works even once the consumer has exited, and prints its exit code.
demo:
	uv run python deploy/make_env.py
	$(COMPOSE) up --build -d
	$(COMPOSE) up -d --wait postgres superset gateway
	test "$$(docker wait $$($(COMPOSE) ps -aq consumer))" = 0
	$(BOOTSTRAP)
