SHELL := /bin/bash
UV := uv run
LAB := docker compose -f compose.lab.yaml

.PHONY: setup doctor dev demo reset-demo seed-recorded test test-integration test-e2e benchmark benchmark-quick lint typecheck down

setup: ## install Python and web dependencies, pull the default local model if Ollama is present
	uv sync --extra lab --extra agent
	pnpm install
	@command -v ollama >/dev/null && ollama pull $${TRACEBACK_LLM_MODEL:-qwen2.5:7b-instruct} || echo "Ollama not installed: see README (brew install ollama)"

doctor:
	@$(UV) python -m scripts.doctor

dev: ## core stack for development: Postgres in Docker, API + worker + web on the host
	docker compose --profile dev up -d --wait postgres
	$(UV) alembic upgrade head
	@echo "API :8001  web :5173 (Ctrl-C stops everything)"
	@trap 'kill 0' INT TERM; \
	 $(UV) uvicorn apps.api.main:app --reload --port 8001 & \
	 $(UV) python -m apps.worker.main & \
	 pnpm --filter web dev & \
	 wait

demo: ## full stack: core + instrumented lab + OpenTelemetry/Prometheus/Jaeger/Loki
	TRACEBACK_ENABLE_LAB_CONTROLS=true docker compose --profile demo up -d --build --wait
	TRACEBACK_ENABLE_LAB_CONTROLS=true $(LAB) --profile demo up -d --build --wait
	@echo "Web http://localhost:3000   Jaeger http://localhost:16686   Prometheus http://localhost:9090"

reset-demo: ## stop faults and traffic, restore baseline configuration
	curl -fsS -X POST http://localhost:8001/api/v1/lab/reset

seed-recorded: ## load recorded incidents (genuine completed investigations) for lab-free demos
	$(UV) python -m scripts.seedRecorded

test: ## unit tests (no services, mock LLM only)
	$(UV) pytest -q
	pnpm --filter web test

test-integration: ## needs `docker compose --profile dev up -d postgres`
	$(UV) pytest -q -m integration

test-e2e: ## Playwright against a real API + database
	pnpm --filter web exec playwright install chromium
	pnpm --filter web test:e2e

benchmark-quick:
	$(UV) python -m evaluations.experiments.run --suite quick

benchmark:
	$(UV) python -m evaluations.experiments.run --suite standard

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .
	pnpm --filter web lint

typecheck:
	$(UV) mypy tracebackEngine apps evaluations
	pnpm --filter web typecheck

down:
	-$(LAB) --profile demo --profile observability down
	-docker compose --profile core --profile demo --profile dev --profile evaluation down
