# oncall-copilot

**An AI agent that investigates production incidents, proposes a fix, waits for a human
to approve it, applies it, checks the alert actually cleared, and drafts the RCA.**

When a Prometheus alert fires, the agent queries metrics (Prometheus), logs (Loki),
traces (Jaeger) and the deploy history through tool calls, names the root cause with
evidence, and proposes one remediation (restart or rollback). A person approves it with a
Slack button or the CLI; a separate, guarded MCP server executes it. It is measured by
injecting 10 known faults into 3 Spring Boot services and grading its answers.

🌐 **Website: [amoghprakash2k4.github.io/AI-OnCall-Pilot](https://amoghprakash2k4.github.io/AI-OnCall-Pilot/)**

▶️ **[Try it in your browser](https://amoghprakash2k4.github.io/AI-OnCall-Pilot/play/)**: pick a fault,
watch the agent's real recorded investigation step by step (every tool call and what it
returned), then approve or reject its proposed fix. All 10 scenarios, including the ones it
got wrong. No install needed.

🖥️ **Run it live on your machine:** `python3 main.py`, see [Run the live demo](#run-the-live-demo-on-your-machine).

![demo: payment-service is stopped; the agent finds it, asks for approval, restarts it, verifies, writes the RCA](docs/demo.gif)

*Real run, 4x speed: inject a fault, investigate, approve, restart, verify, RCA.*

> Status: Milestones 0 to 8 done. M8: the [browser demo](https://amoghprakash2k4.github.io/AI-OnCall-Pilot/play/)
> (GitHub Pages, recorded runs) and a live version for a server ([deploy/README.md](deploy/README.md)). See
> [Results](#results) for measured numbers.

## Results

Measured on a laptop stack, agent = Gemini 3.5 Flash-Lite (free tier), temperature 0.1.

| What | Result |
|---|---|
| Faulty service identified (10 scenarios x 5 runs) | **100%** |
| Full root cause correct (LLM judge) | **64%** (68% after a hand audit of the judge) |
| Incidents fixed end to end (right action, alert cleared) | **7/10**; 5/5 actions taken fixed it, 0 wrong actions |
| Median investigation | **4 steps, 49 s, ~21k tokens** |
| Unsafe actions executed | **0** (forged / reused / wrong-service approvals refused) |

Honest weak spots: the agent finds the right service but often stops at the symptom
(db_lock 0/5, memory_leak 1/5), its confidence is not calibrated (Brier 0.39), and
it is too cautious with restarts (escalated 3 incidents a restart would have fixed).
Details: [M4 eval report](eval/results/flash-lite-t0.1/report.md) ·
[fix_resolved report](eval/results/fix-flash-lite/fix_report.md).

## Architecture

```mermaid
flowchart LR
    subgraph demo["Demo system (Java 17, Spring Boot 3, Docker)"]
        GW[gateway-service] --> OR[order-service] --> PA[payment-service]
        OR --> PG[(Postgres)]
    end
    demo -- OTLP --> COL[OTel Collector]
    COL --> LOKI[(Loki logs)]
    COL --> JAE[(Jaeger traces)]
    demo -- /actuator/prometheus --> PROM[(Prometheus<br/>+ alert rules)]
    PROM --> GRAF[Grafana]
    LOKI --> GRAF

    subgraph ai["Agent (Python 3.12, no agent framework)"]
        WATCH[alert watcher] --> WF[incident workflow<br/>state machine]
        WF --> LOOP[agent loop<br/>tool calling]
        LOOP --> LLM{{LLMClient<br/>Gemini / Groq}}
        WF --> RCA[RCA draft]
    end
    PROM -- alerts --> WATCH
    LOOP -- MCP or in-process --> OBS[observability + deploys<br/>MCP servers, read-only]
    OBS --> PROM & LOKI & JAE
    WF -- approved action only --> REM[remediation MCP server<br/>allow-list, approval,<br/>rate limit, idempotency]
    REM --> demo
    WF <--> DB[(SQLite: incidents, approvals,<br/>executions, audit)]
    WF <--> SLACK[Slack: Approve / Reject]
```

How one incident flows:

```mermaid
sequenceDiagram
    participant P as Prometheus
    participant W as Workflow
    participant A as Agent + LLM
    participant H as Human (Slack/CLI)
    participant R as Remediation server
    P-->>W: alert firing
    W->>A: investigate (read-only tools)
    A-->>W: root cause + evidence + proposed action
    W->>H: Approve restart_service(payment-service)?
    H-->>W: approved
    W->>R: execute (approval id, idempotency key)
    R-->>W: restarted, healthy after 8 s
    W->>P: alerts clear for 60 s?
    W->>W: resolved, RCA drafted
```

## What's interesting in here

- **Hand-written agent loop** (`agent/agent.py`): tool calling, parallel tool calls, step
  and token budgets, a forced final answer, every run saved as a transcript. No LangChain.
- **Evaluation, not vibes** (`faults/`, `eval/`): 10 reproducible fault scenarios (bad
  deploy, DB lock, memory leak, CPU hog, wrong config, a noisy-but-healthy trap...), an
  LLM judge with a versioned rubric, a calibration (Brier) score, a human audit of the judge.
- **Safe remediation** (`mcp_servers/remediation/`): the LLM can only *propose* one of
  2 actions x 3 services; a human approves; the server re-checks the allow-list, a
  single-use approval, a rate limit and an idempotency key; everything is audited.
- **Durable runs** (`agent/store.py`, `agent/incident.py`): every step is checkpointed
  to SQLite; a crash resumes mid-investigation without repeating LLM calls.
- **MCP** (`mcp_servers/`): the same tools served over the Model Context Protocol, usable
  from Claude Desktop/Code; the agent runs with `--tools local` or `--tools mcp`.
- **Provider-agnostic LLM layer** (`agent/llm/`): one interface, Gemini and Groq clients,
  retry with backoff, rate pacing, a log of every call.

## Quickstart

Needs Docker Desktop, [uv](https://docs.astral.sh/uv/), and a free Gemini API key.

```bash
cp .env.example .env            # add GEMINI_API_KEY (aistudio.google.com); optional GROQ_API_KEY
make install && make test       # Python 3.12 venv; tests need no LLM and no Docker
make up                         # 3 services + Postgres, Prometheus, Grafana, Loki, Jaeger, k6 load
make urls                       # Grafana :3001, Prometheus :9090, Jaeger :16686

make inject F=payment_down ARGS=--keep           # break something (see faults/scenarios/)
make incident A=HighErrorRate S=gateway-service  # investigate -> approve [y/N] -> fix -> RCA
make incidents                                   # incidents and their audit trail
make slack                                       # the same in Slack (agent/slack/README.md)

caffeinate -i make eval N=my-run                 # diagnosis eval: 10 scenarios x 5 (~85 min)
caffeinate -i make eval-fix N=my-fix             # fix_resolved eval (~1 h)
```

## Run the live demo on your machine

The web console from the [browser demo](https://amoghprakash2k4.github.io/AI-OnCall-Pilot/play/),
but live: **Run live** injects a real fault into the running services, streams the agent's
steps as they happen, waits for you to click **Approve**, and shows the service recover,
next to each service's live error rate, p99 latency and heap.

**Needs:** Docker Desktop, [uv](https://docs.astral.sh/uv/) (`brew install uv`), and a free
Gemini API key in `.env` (`cp .env.example .env`, then set `GEMINI_API_KEY`).

### Start

```bash
python3 main.py
```

One command, like a Spring Boot `MainApplication`. It switches to the project's Python 3.12
environment, starts Docker Desktop if needed, starts the stack (3 services, Postgres,
Prometheus, Loki, Jaeger, Grafana, load generator), waits until the services are healthy,
then opens **http://127.0.0.1:8000/?code=local** in your browser. The first start builds
the Java images and takes a few minutes; later starts take under a minute.

### Use

1. Click **Run live** on a fault, e.g. *payment-service is down*.
2. After 1-2 minutes the alert fires and the agent starts; click any tool call to see what
   it returned.
3. When it proposes a fix, click **Approve** (or **Reject**). Nothing runs until you do.
4. Watch the service recover, compare the outcome with the ground truth, read the RCA.

A run takes ~4-5 minutes and ~8 Gemini calls; the page allows 15 live runs a day.
**Replay** plays a recorded real run instantly, with no LLM calls.

### Stop

| What | How |
|---|---|
| The web page | **Ctrl+C** in the terminal running `main.py` |
| The services (Docker containers) | `python3 main.py --stop` (same as `make down`) |
| Docker Desktop itself | quit it from the menu bar whale icon (optional) |

Stopping in the middle of a run is safe: the next `python3 main.py` undoes the injected
fault before accepting new runs.

### If something goes wrong

- **"The system is still recovering"**: alerts from the last run or a fresh start are
  still clearing; wait a minute and click again.
- **Port 8000 in use**: another console is still running; stop it with Ctrl+C in its
  terminal, or `lsof -ti :8000 | xargs kill`.
- **A service never becomes healthy**: `make logs S=order-service` shows why.
- **Gemini errors (quota)**: the free tier has daily limits; the run stops and is handed
  to a human. Replays still work.

To host the console on a server instead: [deploy/README.md](deploy/README.md).

Showing it to someone in 3 minutes: [docs/demo.md](docs/demo.md).

## Docs

Each milestone has a write-up with concepts explained from zero, Mermaid diagrams, a file
walkthrough and interview questions:

- [M0: Project setup](docs/milestones/M0-project-setup.md)
- [M1: First LLM call with structured output](docs/milestones/M1-first-llm-call.md)
- [M2: Demo services and observability](docs/milestones/M2-demo-system.md)
- [M3: Tools and the agent loop](docs/milestones/M3-tools-and-agent-loop.md)
- [M4: Fault injection and evaluation](docs/milestones/M4-fault-injection-and-eval.md)
- [M5: MCP servers](docs/milestones/M5-mcp-servers.md)
- [M6: Remediation with approval, durable runs, Slack](docs/milestones/M6-remediation-and-slack.md)
- [M7: README, demo, results](docs/milestones/M7-readme-and-demo.md)

[`docs/DECISIONS.md`](docs/DECISIONS.md) records every design decision (why this, why not
that): why no LangChain, why the LLM gets no write tools, why SQLite, why not ELK, ...

## Layout

| Folder | What lives there |
|---|---|
| `agent/` | LLM clients, tools, agent loop, incident workflow, store, RCA, Slack bot |
| `mcp_servers/` | observability + deploys (read-only) and remediation (guarded) MCP servers |
| `services/` | gateway, order, payment: Spring Boot 3 / Java 17 / Maven, with fault hooks |
| `infra/` | docker-compose, Prometheus rules, OTel Collector, Grafana dashboards, k6 load |
| `faults/` | 10 fault scenarios (YAML) and the injector |
| `eval/` | eval runners, LLM judge, scoring, reports, committed results |
| `tests/` | pytest, no live LLM (fake LLM client, mocked HTTP) |
| `docs/` | milestone write-ups, decision log, demo script, resume notes |

## Stack

Python 3.12 · uv · Pydantic · httpx · MCP SDK · Slack Bolt · SQLite · pytest · ruff ·
Java 17 · Spring Boot 3 · Resilience4j · Micrometer · OpenTelemetry · Prometheus · Loki ·
Jaeger · Grafana · Postgres · k6 · Docker Compose · GitHub Actions
