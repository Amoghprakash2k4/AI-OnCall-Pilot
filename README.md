# oncall-copilot

An AI agent that investigates production incidents. When an alert fires, it queries
Prometheus metrics, Loki logs, Jaeger traces and the deploy history, names a likely
root cause with evidence, and drafts an RCA. It is evaluated by injecting known faults
into demo services and scoring its answers.

> Status: Milestone 6 done: the agent proposes a fix, a human approves it (Slack or CLI), it runs with allow-list/idempotency/audit, is verified against the alerts, and an RCA is drafted. M4 eval: faulty service found in 100% of runs, full root cause in 64% (68% audited), median 49 s. fix_resolved eval: 7/10 incidents fixed end to end, 0 wrong actions. Next: Milestone 7 (README, demo).

## Docs

- [`docs/milestones/`](docs/milestones/): one explained write-up per milestone, with diagrams
  - [M0: Project setup](docs/milestones/M0-project-setup.md)
  - [M1: First LLM call with structured output](docs/milestones/M1-first-llm-call.md)
  - [M2: Demo services and observability](docs/milestones/M2-demo-system.md)
  - [M3: Tools and the agent loop](docs/milestones/M3-tools-and-agent-loop.md)
  - [M4: Fault injection and evaluation](docs/milestones/M4-fault-injection-and-eval.md) · [latest eval report](eval/results/flash-lite-t0.1/report.md)
  - [M5: MCP servers](docs/milestones/M5-mcp-servers.md)
  - [M6: Remediation with approval, durable runs, Slack](docs/milestones/M6-remediation-and-slack.md)
- [`docs/DECISIONS.md`](docs/DECISIONS.md): every design decision: why this, why not that
- [`CLAUDE.md`](CLAUDE.md): current status and rules for AI coding assistants

## Layout

| Folder         | What lives there                                                  |
|----------------|-------------------------------------------------------------------|
| `agent/`       | Python 3.12 agent: config, LLM clients, tools, the agent loop     |
| `services/`    | Three Spring Boot demo services the agent investigates            |
| `infra/`       | docker-compose, Prometheus, Grafana, Loki, Jaeger, OTel collector |
| `faults/`      | Fault injection scripts and scenario definitions                  |
| `eval/`        | Evaluation harness and results                                    |
| `mcp_servers/` | MCP servers exposing the agent's tools                            |
| `tests/`       | pytest tests (no live LLM needed)                                 |
| `docs/`        | Milestone explanations and the decision log                       |

## Quickstart

```bash
cp .env.example .env      # then fill in GEMINI_API_KEY (free at aistudio.google.com)
make install              # creates .venv with Python 3.12 via uv
make test                 # runs pytest
make lint                 # ruff lint + format check
uv run python -m agent.diagnose_v1 examples/db_timeout.json   # diagnose an incident
make up / make down       # start/stop the demo system + observability (Docker)
make urls                 # Grafana :3001, Prometheus :9090, Jaeger :16686, gateway :8090
make investigate A=HighLatency S=gateway-service   # run the agent on an alert
```

The Python project file (`pyproject.toml`) lives at the repo root and `agent/` is the
package, so `python -m agent.<module>` works from the root and the MCP servers can
import the agent's tool code instead of duplicating it.
