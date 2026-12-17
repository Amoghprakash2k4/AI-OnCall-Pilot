# Force Python 3.12 for uv, overriding any UV_PYTHON set in your shell.
export UV_PYTHON := 3.12

COMPOSE_FILE := infra/docker-compose.yml

.PHONY: install test lint format up down ps logs java-test urls investigate inject eval report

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

ps:  ## Show the state of every container
	docker compose -f $(COMPOSE_FILE) ps -a

logs:  ## Follow logs of one service: make logs S=order-service
	docker compose -f $(COMPOSE_FILE) logs -f --tail=50 $(S)

java-test:  ## Build and unit-test the three Spring Boot services
	mvn -B -q -f services/pom.xml verify

urls:  ## Where everything is
	@echo "gateway     http://localhost:8090/api/orders  (version: /version)"
	@echo "order       http://localhost:8091   payment http://localhost:8092"
	@echo "Grafana     http://localhost:3001"
	@echo "Prometheus  http://localhost:9090/alerts"
	@echo "Jaeger      http://localhost:16686"
	@echo "Loki        http://localhost:3100 (query it from Grafana > Explore)"

investigate:  ## Run the agent: make investigate A=HighLatency S=gateway-service [ARGS=--tools=mcp]
	uv run python -m agent.investigate --alert $(A) --service $(S) $(ARGS)

inject:  ## Inject one fault, wait for its alert, undo: make inject F=payment_latency [ARGS=--keep]
	uv run python -m faults.inject $(F) $(ARGS)

eval:  ## Run the eval (resumable): make eval N=flash-lite-t0.1 [ARGS="--repeats 1"]
	uv run python -m eval.run --name $(N) $(ARGS)

report:  ## Write eval/results/<N>/report.md: make report N=flash-lite-t0.1
	uv run python -m eval.report eval/results/$(N)
