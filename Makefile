SHELL := /bin/bash
COMPOSE := docker compose
PG_HOST_PORT ?= 5544
TEST_DB_URL := postgres://ledger_owner:owner@postgres:5432/paisa_test?sslmode=disable
export DATABASE_URL ?= postgresql://ledger_app:app@localhost:$(PG_HOST_PORT)/paisa_test
export OWNER_DATABASE_URL ?= postgresql://ledger_owner:owner@localhost:$(PG_HOST_PORT)/paisa_test
ARGS ?=

.PHONY: help up down logs ps db migrate migrate-down migrate-test test test-docker lint fmt \
        verify-requirements hooks isolation-lab break-it

help: ## Show targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-22s %s\n",$$1,$$2}'

up: ## Start everything (postgres, migrate, api, worker, ollama)
	$(COMPOSE) up --build

down: ## Stop and remove containers (keeps volumes)
	$(COMPOSE) down

logs: ## Tail api + worker logs
	$(COMPOSE) logs -f api worker

ps:
	$(COMPOSE) ps

db: ## Start only Postgres and apply migrations to both databases
	$(COMPOSE) up -d --wait postgres
	$(MAKE) migrate migrate-test

migrate: ## Apply migrations to the dev database
	$(COMPOSE) run --rm migrate --wait up

migrate-down: ## Roll back the latest migration on the dev database
	$(COMPOSE) run --rm migrate --wait rollback

migrate-test: ## Apply migrations to the test database
	$(COMPOSE) run --rm -e DATABASE_URL="$(TEST_DB_URL)" migrate --wait up

test: ## Run the test suite on the host against paisa_test (needs `make db`)
	uv run pytest $(ARGS)

test-docker: ## Run the test suite inside a container
	$(COMPOSE) up -d --wait postgres
	$(MAKE) migrate-test
	$(COMPOSE) --profile test run --rm --build tests pytest -q $(ARGS)

lint: ## ruff lint + format check
	uv run ruff check .
	uv run ruff format --check .

fmt: ## Auto-format
	uv run ruff check --fix .
	uv run ruff format .

verify-requirements: ## Run tests, then check every requirement in requirements.yaml
	-uv run pytest -q $(ARGS)
	uv run python scripts/check_requirements.py

isolation-lab: ## Regenerate docs/isolation.md from two live psql sessions (needs `make db`)
	uv run python scripts/isolation_lab.py

break-it: ## Naive vs serializable vs locked under 100 concurrent payments (uses paisa_test)
	uv run python scripts/break_it.py $(ARGS)

hooks: ## Install pre-commit and commit-msg hooks
	uvx pre-commit install --hook-type pre-commit --hook-type commit-msg
