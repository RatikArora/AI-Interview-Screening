.DEFAULT_GOAL := help
SHELL := /bin/bash
BACKEND := backend

.PHONY: help
help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# --- environment -----------------------------------------------------------

.PHONY: setup
setup: ## Create the virtualenv and install all dependencies
	cd $(BACKEND) && uv sync --all-extras

.PHONY: up
up: ## Start Postgres, Redis and MinIO
	docker compose up -d
	@echo "waiting for services..."
	@until docker compose ps --format json | grep -q healthy; do sleep 1; done
	@docker compose ps

.PHONY: down
down: ## Stop infrastructure (data volumes preserved)
	docker compose down

.PHONY: reset
reset: ## Destroy infrastructure INCLUDING all local data
	docker compose down -v

# --- application -----------------------------------------------------------

.PHONY: api
api: ## Run the FastAPI server with autoreload
	cd $(BACKEND) && PYTHONPATH=src uv run uvicorn screening.api.main:app --reload --port 8000

.PHONY: worker
beat: ## Run the Celery scheduler (reconciles stalled interviews, expires invites)
	cd $(BACKEND) && PYTHONPATH=src uv run celery -A screening.workers.app beat --loglevel=info \
		--schedule $(HOME)/.local/share/ai-screening/celerybeat-schedule

worker: ## Run the Celery worker
	cd $(BACKEND) && PYTHONPATH=src uv run celery -A screening.workers.app worker --loglevel=info \
		-Q preparation,analysis,maintenance,celery

.PHONY: agent
agent: ## Run the LiveKit interviewer agent worker (on the host, not in Docker)
	cd $(BACKEND) && PYTHONPATH=src uv run python -m screening.realtime.worker

.PHONY: voice-models
voice-models: ## Download the free local voice (Whisper ~1.6 GB, Kokoro ~350 MB), used when no OpenAI or ElevenLabs key is set
	cd $(BACKEND) && uv sync --extra local-voice && VOICE_PROVIDER=local PYTHONPATH=src uv run python -c "from screening.realtime import speech; speech.prewarm({})"

.PHONY: interview
interview: ## Take an interview in the terminal: make interview [id=<id>] [sim=1] (no voice; changes nothing)
	cd $(BACKEND) && PYTHONPATH=src uv run python -m screening.realtime.text_interview $(id) $(if $(sim),--simulate) $(if $(log),--log $(abspath $(log)))

.PHONY: migrate
migrate: ## Apply database migrations
	cd $(BACKEND) && uv run alembic upgrade head

.PHONY: revision
revision: ## Autogenerate a migration: make revision m="add x"
	cd $(BACKEND) && uv run alembic revision --autogenerate -m "$(m)"

# --- quality ---------------------------------------------------------------

.PHONY: fmt
fmt: ## Format and autofix
	cd $(BACKEND) && uv run ruff format . && uv run ruff check --fix .

.PHONY: lint
lint: ## Lint and type-check
	cd $(BACKEND) && uv run ruff format --check . && uv run ruff check . && uv run mypy

.PHONY: test
test: ## Run tests (excludes tests that spend money)
	cd $(BACKEND) && uv run pytest -m "not live"

.PHONY: test-live
test-live: ## Run tests that call real provider APIs (COSTS MONEY)
	cd $(BACKEND) && uv run pytest -m live

.PHONY: check
check: lint test ## Everything CI runs

.PHONY: check-providers
check-providers: ## Verify API credentials are valid (free)
	python3 scripts/check_providers.py
