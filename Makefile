# Developer entry points. `make help` lists them.

SHELL := /bin/bash
CORE := services/core
MOCK := services/provider-mock
ASSISTANT := services/assistant
TEST_DB_CONTAINER := tp-test-pg
TEST_DB_PORT ?= 55432
export TP_TEST_DATABASE_URL ?= postgresql+psycopg://travel:travel@localhost:$(TEST_DB_PORT)/travel_test

.PHONY: help up down logs ps clean-data check lint types test test-core test-mock test-assistant test-web \
        test-db test-db-stop openapi evals evals-live backup azure-deploy azure-down

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

.env:
	cp .env.example .env

up: .env ## Build and start the whole stack (http://localhost:8080)
	docker compose up --build -d --wait
	@echo "Open http://localhost:$${WEB_PORT:-8080}"

down: ## Stop the stack (data volumes are kept)
	docker compose down

logs: ## Follow logs of all services
	docker compose logs -f --tail=100

ps: ## Show service status and health
	docker compose ps

clean-data: ## Stop the stack and DELETE all data volumes
	docker compose down -v

backup: ## Dump the application database to backup.sql
	docker compose exec -T postgres sh -c 'pg_dump -U "$$POSTGRES_USER" "$$POSTGRES_DB"' > backup.sql
	@echo "Wrote backup.sql (restore with: docker compose exec -T postgres psql -U travel travel < backup.sql)"

check: lint types test ## Everything a change must pass

lint: ## Lint and format check, all services
	cd $(CORE) && uv run ruff check . && uv run ruff format --check .
	cd $(MOCK) && uv run ruff check . && uv run ruff format --check .
	cd $(ASSISTANT) && uv run ruff check . && uv run ruff format --check .
	cd evals && uv run ruff check . && uv run ruff format --check .
	cd web && npm run lint && npm run check:api

types: ## Static type checks, all services
	cd $(CORE) && uv run pyright
	cd $(MOCK) && uv run pyright
	cd $(ASSISTANT) && uv run pyright
	cd web && npm run typecheck

test: test-mock test-core test-assistant test-web ## All test suites

test-db: ## Start a throwaway PostgreSQL for the core tests
	@docker inspect $(TEST_DB_CONTAINER) >/dev/null 2>&1 || docker run -d --name $(TEST_DB_CONTAINER) \
		-e POSTGRES_USER=travel -e POSTGRES_PASSWORD=travel -e POSTGRES_DB=travel_test \
		-p 127.0.0.1:$(TEST_DB_PORT):5432 postgres:18 >/dev/null
	@docker start $(TEST_DB_CONTAINER) >/dev/null
	@until docker exec $(TEST_DB_CONTAINER) pg_isready -U travel -d travel_test -q; do sleep 0.5; done

test-db-stop: ## Remove the throwaway PostgreSQL
	-docker rm -f $(TEST_DB_CONTAINER)

test-core: test-db ## Core tests (real PostgreSQL + the real provider mock process)
	cd $(CORE) && uv run pytest

test-mock: ## Provider mock tests (contract semantics, concurrency, Schemathesis)
	cd $(MOCK) && uv run pytest

test-assistant: ## Assistant tests (deterministic, no model access)
	cd $(ASSISTANT) && uv run pytest

test-web: ## Frontend unit tests and production build
	cd web && npm test && npm run build

openapi: ## Regenerate the committed API contract and the frontend types
	cd $(CORE) && uv run python -m travel_core.openapi > openapi.json
	cd web && npm run gen:api

evals: ## Deterministic evaluations against the running stack (no model access, no cost)
	cd evals && uv run python run_evals.py --suite deterministic

evals-live: ## Model-backed assistant evaluations (needs ANTHROPIC_API_KEY; spends money, see evals/README.md)
	cd evals && uv run python run_evals.py --suite live

azure-deploy: ## Deploy or update the hosted demo on Azure Container Apps (see deploy/azure/README.md)
	./deploy/azure/deploy.sh

azure-down: ## DELETE the hosted demo and its data
	./deploy/azure/down.sh --yes
