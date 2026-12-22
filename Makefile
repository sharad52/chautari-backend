.DEFAULT_GOAL := help
SHELL := /usr/bin/env bash
.SHELLFLAGS := -eu -o pipefail -c

UV ?= uv
COMPOSE ?= docker compose

.PHONY: help
help: ## List the commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

# ---- setup ---------------------------------------------------------------
.PHONY: install
install: ## Install dependencies and the git hooks
	$(UV) sync
	$(UV) run pre-commit install

.env:
	@echo "No .env yet: run  cp .env.example .env  and replace the change-me values." >&2; exit 1

# ---- local services --------------------------------------------------------
.PHONY: up up-app down reset ps logs
up: .env ## Start PostgreSQL, Redis, storage and Mailpit, and wait until healthy
	$(COMPOSE) up -d --wait postgres redis storage mailpit

up-app: .env ## Also build and start the API and worker containers
	$(COMPOSE) --profile app up -d --build --wait

down: ## Stop local services (data is kept)
	$(COMPOSE) --profile app down

reset: ## Stop local services and delete their data
	$(COMPOSE) --profile app down --volumes

ps: ## Show service status
	$(COMPOSE) --profile app ps

logs: ## Follow service logs
	$(COMPOSE) --profile app logs -f --tail=100

# ---- run -------------------------------------------------------------------
.PHONY: dev worker migrate migration seed openapi
dev: .env ## Run the API with reload
	$(UV) run chautari api --reload

worker: .env ## Run the background worker
	$(UV) run chautari worker

migrate: .env ## Apply migrations
	$(UV) run alembic upgrade head

migration: .env ## Generate a migration: make migration m="add guides" (review it before committing)
	@test -n "$(m)" || { echo 'Usage: make migration m="what changed"' >&2; exit 1; }
	$(UV) run alembic revision --autogenerate -m "$(m)"

seed: .env ## Load demo content (development only)
	$(UV) run chautari seed

openapi: ## Export the OpenAPI document to docs/api/
	$(UV) run chautari openapi

# ---- quality ---------------------------------------------------------------
.PHONY: format lint typecheck test check audit secrets
format: ## Format code and apply safe lint fixes
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

lint: ## Lint and check formatting
	$(UV) run ruff check .
	$(UV) run ruff format --check .

typecheck: ## Type check (strict)
	$(UV) run mypy

test: ## Run tests (integration tests start PostgreSQL and Redis in Docker)
	$(UV) run pytest --cov --cov-report=term

check: lint typecheck test ## Lint, format check, type check and tests

audit: ## Check locked dependencies for known vulnerabilities
	@req=$$(mktemp); trap 'rm -f "$$req"' EXIT; \
	$(UV) export --frozen --all-groups --no-emit-project --format requirements-txt -o "$$req" >/dev/null; \
	$(UV) run pip-audit --strict --disable-pip --require-hashes -r "$$req"

GITLEAKS := docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR):/repo:ro" zricethezav/gitleaks:v8.30.1

secrets: ## Scan the working tree and the git history for secrets (gitleaks)
	$(GITLEAKS) dir /repo --config /repo/.gitleaks.toml --redact --exit-code 1
	@if git rev-parse --verify -q HEAD >/dev/null; then \
		$(GITLEAKS) git /repo --config /repo/.gitleaks.toml --redact --exit-code 1; \
	else echo "No commits yet: history scan skipped."; fi

# ---- images and cleanup ----------------------------------------------------
.PHONY: docker-build clean
docker-build: ## Build the API and worker image
	docker build -t chautari-backend:local .

clean: ## Remove caches and coverage files
	rm -rf .mypy_cache .ruff_cache .pytest_cache .coverage htmlcov
	find . -type d -name __pycache__ -not -path './.venv/*' -prune -exec rm -rf {} +
