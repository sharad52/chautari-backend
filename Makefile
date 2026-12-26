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
.PHONY: up up-app checkout down reset ps logs
up: .env ## Start PostgreSQL, Redis and Mailpit, and wait until healthy
	$(COMPOSE) up -d --wait postgres redis mailpit

up-app: .env ## Also build and start the API and worker containers
	$(COMPOSE) --profile app up -d --build --wait

checkout: .env ## Start the test payment page, https://checkout.localhost
	$(COMPOSE) up -d --build --wait checkout

down: ## Stop local services (data is kept)
	$(COMPOSE) --profile app down

reset: ## Stop local services and delete their data
	$(COMPOSE) --profile app down --volumes

ps: ## Show service status
	$(COMPOSE) --profile app ps

logs: ## Follow service logs
	$(COMPOSE) --profile app logs -f --tail=100

# ---- run -------------------------------------------------------------------
.PHONY: dev worker migrate migration storage seed openapi
dev: .env ## Run the API with reload
	$(UV) run chautari api --reload

worker: .env ## Run the background worker
	$(UV) run chautari worker

migrate: .env ## Apply migrations
	$(UV) run alembic upgrade head

migration: .env ## Generate a migration: make migration m="add guides" (review it before committing)
	@test -n "$(m)" || { echo 'Usage: make migration m="what changed"' >&2; exit 1; }
	$(UV) run alembic revision --autogenerate -m "$(m)"

storage: .env ## Create the S3 bucket and make its media files public
	$(UV) run chautari storage:setup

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

# Each part keeps its own coverage data, so the parts can run at the same time.
.PHONY: test-unit test-integration test-integration-1 test-integration-2 coverage
test-unit: ## Run the unit tests (no services needed)
	COVERAGE_FILE=.coverage.unit $(UV) run pytest tests/unit --cov --cov-report=

test-integration: ## Run the integration tests on real PostgreSQL and Redis
	@$(MAKE) --no-print-directory -j2 --output-sync=target test-integration-1 test-integration-2

test-integration-1 test-integration-2: test-integration-%: # one half, on its own schema
	CHAUTARI_TEST_HALF=$* COVERAGE_FILE=.coverage.integration$* \
		$(UV) run pytest tests/integration --cov --cov-report=

coverage:
	$(UV) run coverage combine .coverage.unit .coverage.integration1 .coverage.integration2
	$(UV) run coverage report
	$(UV) run python -m tests.contract

test: ## Run all tests, with coverage
	@$(MAKE) --no-print-directory -j3 --output-sync=target test-unit test-integration-1 test-integration-2
	@$(MAKE) --no-print-directory coverage

check: ## Lint, format check, type check and tests, run at the same time
	@$(MAKE) --no-print-directory -j4 --output-sync=target lint typecheck test-unit \
		test-integration-1 test-integration-2
	@$(MAKE) --no-print-directory coverage

.PHONY: e2e
e2e: ## Run the frontend's end-to-end tests against this backend: make e2e args="--part 1/2"
	$(UV) run python -m tests.e2e.run $(args)

audit: ## Check locked dependencies for known vulnerabilities
	@req=$$(mktemp); trap 'rm -f "$$req"' EXIT; \
	$(UV) export --frozen --all-groups --no-emit-project --format requirements-txt -o "$$req" >/dev/null; \
	: "CVE-2026-137940: a crash in ImageMath with TIFF images. We use neither; no fix is released."; \
	$(UV) run pip-audit --ignore-vuln GHSA-rr9w-vmjp-9cg9 --strict --disable-pip --require-hashes -r "$$req"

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
