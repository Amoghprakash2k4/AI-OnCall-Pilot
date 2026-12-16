# Force Python 3.12 for uv, overriding any UV_PYTHON set in your shell.
export UV_PYTHON := 3.12

COMPOSE_FILE := infra/docker-compose.yml

.PHONY: install test lint format up down

install:  ## Create .venv and install all dependencies (incl. dev)
	uv sync

test:  ## Run the test suite
	uv run pytest

lint:  ## Lint and check formatting (what CI runs)
	uv run ruff check .
	uv run ruff format --check .

format:  ## Auto-fix lint issues and format code
	uv run ruff check --fix .
	uv run ruff format .

up:  ## Start the demo system and observability stack
	@test -f $(COMPOSE_FILE) || { echo "$(COMPOSE_FILE) does not exist yet (added in Milestone 2)"; exit 1; }
	docker compose -f $(COMPOSE_FILE) up -d --build

down:  ## Stop the stack
	@test -f $(COMPOSE_FILE) || { echo "$(COMPOSE_FILE) does not exist yet (added in Milestone 2)"; exit 1; }
	docker compose -f $(COMPOSE_FILE) down
