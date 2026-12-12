SHELL := /bin/bash
.DEFAULT_GOAL := help

# backend/uv.lock must stay portable (CI, Docker): resolve against public PyPI even on machines
# whose global config points uv/pip at a private package mirror.
export UV_DEFAULT_INDEX := https://pypi.org/simple
unexport UV_INDEX_URL PIP_INDEX_URL UV_EXTRA_INDEX_URL

UV := uv run --locked
PAPERZ_DB_PORT ?= 5432
# Password of the dev Postgres started by `make dev-db`: docker compose reads PAPERZ_DB_PASSWORD
# from .env (default "paperz" -- see docker-compose.yml and .env.example), so the local API must
# use the same one. Precedence: the environment, then .env, then the development default.
DEV_DB_PASSWORD := $(if $(PAPERZ_DB_PASSWORD),$(PAPERZ_DB_PASSWORD),$(shell grep -E '^PAPERZ_DB_PASSWORD=' .env 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '\r\n'))
ifeq ($(strip $(DEV_DB_PASSWORD)),)
DEV_DB_PASSWORD := paperz
endif
# Local dev database URL; the dev targets use it only when PAPERZ_DATABASE_URL is not set.
DEV_DATABASE_URL := postgresql+asyncpg://paperz:$(DEV_DB_PASSWORD)@localhost:$(PAPERZ_DB_PORT)/paperz

# One throwaway test database per checkout (see CONTRIBUTING.md, "Tests").
TEST_PROJECT := paperz-test-$(shell basename "$(CURDIR)" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9_\n' '-')
TEST_COMPOSE := docker compose -p $(TEST_PROJECT) -f docker-compose.test.yml

# Isolated E2E stack (own compose project + host port, never collides with `make dev`).
E2E_PROJECT := paperz-e2e
E2E_COMPOSE := docker compose -p $(E2E_PROJECT) -f docker-compose.e2e.yml
E2E_WEB_PORT ?= 18080

.PHONY: help install dev dev-db dev-api dev-web migrate lint lint-backend lint-frontend fmt \
	test test-backend test-frontend test-db-up test-db-down openapi openapi-check \
	e2e e2e-down llm-eval leaks

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-15s %s\n", $$1, $$2}'

install: ## Install backend and frontend dependencies from the lockfiles
	cd backend && uv sync --locked
	cd frontend && pnpm install --frozen-lockfile

dev: ## Run the full stack in Docker (http://localhost:8080)
	docker compose up --build

dev-db: ## Start only Postgres for local development
	docker compose up -d --wait postgres

dev-api: dev-db ## Run the API locally with autoreload (http://localhost:8000)
	cd backend && PAPERZ_DATABASE_URL="$${PAPERZ_DATABASE_URL:-$(DEV_DATABASE_URL)}" $(UV) alembic upgrade head
	cd backend && PAPERZ_DATABASE_URL="$${PAPERZ_DATABASE_URL:-$(DEV_DATABASE_URL)}" $(UV) uvicorn paperz.main:app --reload

dev-web: ## Run the Vite dev server (http://localhost:5173, proxies /api to :8000)
	cd frontend && pnpm dev

migrate: dev-db ## Apply migrations to the dev database
	cd backend && PAPERZ_DATABASE_URL="$${PAPERZ_DATABASE_URL:-$(DEV_DATABASE_URL)}" $(UV) alembic upgrade head

lint: lint-backend lint-frontend ## Lint and type-check everything

lint-backend:
	cd backend && $(UV) ruff check . && $(UV) ruff format --check . && $(UV) mypy

lint-frontend:
	cd frontend && pnpm -s lint && pnpm -s typecheck

fmt: ## Auto-format
	cd backend && $(UV) ruff format . && $(UV) ruff check --fix .

test: test-backend test-frontend ## Run all tests (starts this worktree's test database)

# Uses $PAPERZ_DATABASE_URL when set (CI); otherwise this worktree's throwaway Postgres.
test-backend:
	@if [ -z "$$PAPERZ_DATABASE_URL" ]; then \
		$(TEST_COMPOSE) up -d --wait >/dev/null || exit 1; \
		port=$$($(TEST_COMPOSE) port postgres 5432 | cut -d: -f2); \
		export PAPERZ_DATABASE_URL=postgresql+asyncpg://paperz:paperz@localhost:$$port/paperz; \
	fi; \
	cd backend && $(UV) alembic upgrade head && $(UV) pytest

test-frontend:
	cd frontend && pnpm -s test

test-db-up: ## Start this worktree's test database
	$(TEST_COMPOSE) up -d --wait

test-db-down: ## Remove this worktree's test database
	$(TEST_COMPOSE) down -v

openapi: ## Regenerate backend/openapi.json and the frontend API client
	cd backend && $(UV) python -m paperz.openapi openapi.json
	cd frontend && pnpm -s gen:api

openapi-check: openapi ## Fail if the committed API contract is out of date
	git diff --exit-code -- backend/openapi.json frontend/src/api/schema.d.ts

leaks: ## Leak check of the tracked files (see CONTRIBUTING.md, "Leak checks"); gitleaks runs in pre-commit/CI
	sh scripts/check_leaks.sh

# Each `make e2e` run starts from a clean stack (volumes wiped), so the suite always exercises
# the fresh-bootstrap path (admin setup included).
#
# The seeded default exploration depth is 1 (migration 0006), but the E2E suite needs enough
# queued items to exercise pause/bump and to keep testing "no queue item deeper than max depth",
# so it pins the e2e stack's `exploration.max_depth` back to 2 explicitly here (SQL on the e2e
# postgres, after migrations have run — the api service's healthcheck implies that).
e2e: ## Build the isolated E2E stack (docker-compose.e2e.yml) and run the Playwright suite
	$(E2E_COMPOSE) down -v >/dev/null 2>&1 || true
	$(E2E_COMPOSE) up -d --build --wait --scale worker=2
	$(E2E_COMPOSE) exec -T postgres psql -U paperz -d paperz -v ON_ERROR_STOP=1 \
		-c "UPDATE settings SET value = '2'::jsonb, updated_at = now() WHERE key = 'exploration.max_depth' AND value = '1'::jsonb"
	cd frontend && pnpm exec playwright install chromium
	cd frontend && E2E_BASE_URL=http://127.0.0.1:$(E2E_WEB_PORT) \
		pnpm exec playwright test -c ../e2e/playwright.config.ts

e2e-down: ## Stop and remove the E2E stack (volumes included)
	$(E2E_COMPOSE) down -v

# Opt-in, costs real money: runs the real prompts on papers of the live library inside the
# running stack's worker, which already has PAPERZ_MISTRAL_API_KEY from .env, and copies the
# Markdown report to the private, non-exported eval directory (EVAL_DIR below).
# Usage: make llm-eval PAPERS="<id> <id>" [LIBRARY=3] [LABEL=x]
PLAN_DIR := planning
EVAL_DIR := $(PLAN_DIR)/eval
llm-eval: ## Opt-in: eval the real prompts on live-library papers (needs the dev stack + Mistral key)
	docker compose exec -T worker python -m paperz.devtools.llm_eval \
		$(foreach p,$(PAPERS),--paper $(p)) $(if $(LIBRARY),--library $(LIBRARY)) \
		--label $(or $(LABEL),run) --out /tmp/llm-eval
	mkdir -p $(EVAL_DIR)
	docker compose cp worker:/tmp/llm-eval/. $(EVAL_DIR)/
