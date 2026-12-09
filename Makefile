# DeployRisk developer commands. Run `make help`.
SHELL := /bin/bash
PY    ?= python3.12
VENV  := .venv
BIN   := $(VENV)/bin
CORE  := core
API   := api

.DEFAULT_GOAL := help

.PHONY: help
help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---- setup ------------------------------------------------------------------
$(BIN)/activate:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip

.PHONY: install
install: $(BIN)/activate ## Create .venv and install core and api with dev tools
	$(BIN)/pip install -q -e '$(CORE)[dev]' -e '$(API)[dev]'

# ---- docker stack -----------------------------------------------------------
.PHONY: up
up: ## Start pg-test, pg-prod, pg-shadow and app-db, and wait until healthy
	docker compose up -d --wait

.PHONY: down
down: ## Stop the stack (keep data)
	docker compose down

.PHONY: reset
reset: ## Stop the stack and delete all database volumes
	docker compose down -v

.PHONY: seed
seed: demo-repo ## Load the demo databases and build the demo app repo
	./demo/seed.sh

.PHONY: demo-repo
demo-repo: ## Build the demo Next.js app git repo into demo/.generated/
	./demo/make_app_repo.sh > /dev/null

# The demo DSNs are the local docker-compose defaults; pg_dump runs inside pg-shadow.
RO_DSN := postgresql://deployrisk_ro:deployrisk_ro
DEMO_ENV := DEPLOYRISK_TEST_DSN=$(RO_DSN)@localhost:54321/app \
	DEPLOYRISK_PROD_DSN=$(RO_DSN)@localhost:54322/app \
	DEPLOYRISK_BASELINE_DSN=$(RO_DSN)@localhost:54322/app_baseline \
	DEPLOYRISK_SHADOW_DSN=postgresql://deployrisk_shadow:deployrisk_shadow@localhost:54323/postgres \
	DEPLOYRISK_PG_DUMP="docker exec -e PGPASSWORD deployrisk-pg-shadow pg_dump" \
	DEPLOYRISK_DUMP_SOURCE_DSN=$(RO_DSN)@pg-prod:5432/app

.PHONY: demo
demo: ## Analyze both demo releases; reports in demo/.generated/ (needs `make up seed`)
	cd demo && $(DEMO_ENV) ../$(BIN)/deployrisk analyze --release-ref release/142 \
		--sql-patch patches/good --coverage coverage/good.lcov \
		-o .generated/report-good.md --fail-on never
	cd demo && $(DEMO_ENV) ../$(BIN)/deployrisk analyze --release-ref release/142-flawed \
		--sql-patch patches/flawed --coverage coverage/flawed.lcov \
		-o .generated/report-flawed.md --fail-on never

.PHONY: docker-build
docker-build: ## Build the core CLI image and the api/worker image
	docker compose --profile tools --profile service build core api

.PHONY: service
service: ## Start the API (localhost:54380/docs) and the worker in docker
	docker compose --profile service up -d --build --wait api
	docker compose --profile service up -d worker

.PHONY: openapi
openapi: ## Regenerate the API contract api/openapi.json
	cd $(API) && ../$(BIN)/python -m deployrisk_api.openapi openapi.json

# ---- quality ----------------------------------------------------------------
.PHONY: lint
lint: ## ruff lint + format check
	for d in $(CORE) $(API); do (cd $$d && ../$(BIN)/ruff check . && ../$(BIN)/ruff format --check .) || exit 1; done

.PHONY: fmt
fmt: ## Auto-fix lint issues and format
	for d in $(CORE) $(API); do (cd $$d && ../$(BIN)/ruff check --fix . && ../$(BIN)/ruff format .) || exit 1; done

.PHONY: typecheck
typecheck: ## mypy (strict)
	cd $(CORE) && ../$(BIN)/mypy
	cd $(API) && ../$(BIN)/mypy

.PHONY: test
test: ## Tests with coverage (tests needing the docker databases skip if they're down)
	cd $(CORE) && ../$(BIN)/pytest --cov --cov-report=term
	cd $(API) && ../$(BIN)/pytest --cov --cov-report=term --cov-fail-under=90

.PHONY: coverage-engine
coverage-engine: ## Fail if engine/ coverage is below 80% (Milestone A); run after `make test`
	cd $(CORE) && ../$(BIN)/coverage report --include='*/deployrisk/engine/*' --fail-under=80

.PHONY: test-integration
test-integration: ## Only the tests that need the docker databases
	cd $(CORE) && ../$(BIN)/pytest -m integration

.PHONY: check
check: lint typecheck test coverage-engine ## Everything CI runs
