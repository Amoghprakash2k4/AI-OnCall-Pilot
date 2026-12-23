# CLAUDE.md — oncall-copilot

Read this file first in every new session. It says what the project is, where it
stands, the rules for working on it, and the steps that end each milestone. Keep it current:
the **Status** section must be updated at the end of every milestone.

## What this project is

An AI agent that investigates production incidents. When a Prometheus alert fires, the
agent queries metrics (Prometheus), logs (Loki), traces (Jaeger) and deploy history,
names a likely root cause with evidence, proposes a fix, and drafts an RCA. It is
evaluated by injecting known faults into three demo services and scoring its answers.

Portfolio project. The owner (Amogh) is a backend engineer (Java/Spring Boot,
distributed systems, Prometheus/Grafana/OTel) and is **new to LLMs and agents**.
Explain every LLM-specific concept the first time it appears. The owner must be able to
explain every file in an interview, so prefer simple, explicit code over clever code.

## Status

| Milestone | Topic | State |
|---|---|---|
| M0 | Project setup, config, CI | **Done** (2026-12-16), CI green |
| M1 | First LLM call, structured output | **Done** (2026-12-16): Gemini live 4/4; Groq live 2026-12-17 |
| M2 | Demo services + observability stack | **Done** (2026-12-17): all Done-when checks passed live |
| M3 | Tools + agent loop | **Done** (2026-12-17): live 2/2 faults diagnosed (6 and 3 steps) |
| M4 | Fault injection + evaluation | **Done** (2026-12-17): 50 runs, 100% service, 64% correct (68% audited) |
| M5 | MCP servers | **Done** (2026-12-17): read-only servers, `--tools=local|mcp`, live parity |
| M6 | Remediation with approval, durable runs, Slack | **Done** (2026-12-17): fix_resolved 7/10, 0 wrong actions; Slack verified live |
| M7 | README, demo, resume polish | **Done** (2026-12-17): README, demo GIF + script, resume notes |
| M8 | Public demo | **Done** (2026-12-24): GitHub Pages replay site docs/play/ (all 10 scenarios, visitor approves); live server version verified locally, not hosted |

**M0-M8 done** (M8 live hosting optional, paused). Open follow-ups, in order:
0. Optional: host the LIVE demo (the Pages site already covers recruiters). Paused 2026-12-24: Oracle account exists; VCN `oncall-vcn` (wizard, public subnet,
   ingress 80/443 added). Region has ONE availability domain and A1.Flex 2 OCPU/12 GB was "out of
   capacity" in AD-1 and every fault domain. Owner chose to retry with 1 OCPU / 6 GB: BEFORE that,
   slim the demo (lower loadgen RATE, smaller JVM mem_limit) so one core doesn't cause false alerts.
   SSH key for the VM: ~/.ssh/oracle_oncall (public copy ~/Downloads/oracle_oncall.pub; upload the
   file, pasting breaks it). The old instance (129.203.16.39) had an unknown key and was to be
   terminated. Then `bash deploy/setup-vm.sh` (deploy/README.md), verify a live run, add the link to
   the README.
1. M4 regrade (judge rubric rev 2): `uv run python -m eval.run --name flash-lite-t0.1 --rejudge`,
   resumable, limited by Groq's ~200k tokens per rolling 24 h. 6/50 done on 2026-12-17. When
   all 50 are rev 2: `make report N=flash-lite-t0.1`, update the 64% in README, docs/resume.md,
   docs/demo.md, M4 doc §7, M7 doc §3; commit results.jsonl + report.md (D-061).
2. Demo GIF: recorded (docs/demo.gif). Re-record with `vhs scripts/demo.tape` (vhs + ttyd installed
   via brew) when the output changes; the stack must be up and quiet.
3. Experiments: prompt v2 (dig past the symptom; restart resets runtime state, which would
   fix the 3 fix_resolved misses), temperature, Groq as agent, eval with `--tools mcp`.

From M8 (details: docs/milestones/M8-public-demo.md, deploy/README.md):
- `demo/` package: aiohttp server on 127.0.0.1:8000 (`make demo`), SSE events, live runs
  via the real IncidentRunner with a web Approve button (store.decide, by=web-visitor),
  replays from `demo/recordings/*.json` (`make demo-recordings` rebuilds them from
  eval/results/fix-flash-lite). Settings DEMO_* (access code, caps); demo/policy.yaml.
- All docker ports now bind 127.0.0.1 (D-066). Runtime state in demo/state/ (git-ignored).
- Links: `?code=` enables live runs; `?replay=<id>[&skip=1]` opens a replay.
- GitHub Pages (like the Raft repo): `make site` -> docs/play/ (static mode: `<html data-mode=
  "static">`, recordings/*.json + index.json, all 10 scenarios), docs/.nojekyll. Pages source =
  branch main, folder /docs (set once in repo Settings > Pages). URL:
  https://amoghprakash2k4.github.io/AI-OnCall-Pilot/play/ . Replays pause at the proposed action
  for the visitor's Approve/Reject (Reject ends the replay with an honest "escalated" note).

From M6 (details: docs/milestones/M6-remediation-and-slack.md):
- Workflow `agent/incident.py` (IncidentRunner state machine; CLI run/watch/resume/approve/
  reject/list/show; make incident/watch/approve/reject/incidents/slack/eval-fix). State in
  SQLite `agent/store.py` (agent/state/oncall.db, git-ignored): incidents (checkpointed
  RunRecord), approvals, executions (idempotency), audit.
- The LLM only proposes `Diagnosis.proposed_action` (2 actions x 3 services). The remediation
  MCP server `mcp_servers/remediation` (policy.yaml allow-list, rate limit 3/service/hour,
  single-use 15-min approvals, idempotency key `<incident>/<approval>`) is never given to
  the agent; `stdio_servers()` defaults to the read-only servers.
- `investigate(checkpoint=, resume=)` resumes from a saved RunRecord.
- Slack: `agent/slack/` (Bolt Socket Mode). Needs SLACK_BOT_TOKEN, SLACK_APP_TOKEN,
  SLACK_CHANNEL_ID (+ optional SLACK_APPROVER_IDS) in the owner's .env (set 2026-12-17; the
  bot lacks channels:read, so conversations.info returns missing_scope: expected). Verified live.
- fix_resolved eval: `eval/fix.py`, expected actions in each scenario's `expected.actions`;
  results in eval/results/fix-flash-lite/fix_report.md: 7/10; misses = agent escalated instead
  of restarting for live-setting/CPU faults (too cautious, never a wrong action).

From M5 (details: docs/milestones/M5-mcp-servers.md):
- MCP SDK `mcp` 2.3 (API differs from 1.x: `mcp.Client(target)`, low-level
  `Server(name, on_list_tools=..., on_call_tool=..., lifespan=...)`, types use snake_case
  fields e.g. `input_schema`, `is_error`, `read_only_hint`). Inspect `.venv/.../mcp` before
  assuming an API.
- Servers: `mcp_servers/observability`, `mcp_servers/deploys` (read-only, wrap ToolRegistry via
  `mcp_servers/common.build_server`). Client: `agent/tools/mcp_client.McpToolRegistry`;
  mode switch `agent/tools/sources.open_tools`; `--tools local|mcp` on investigate and eval.run.
- M6 remediation server should reuse `build_server` but with destructive annotations and an
  approval gate; keep it a SEPARATE server (D-048).
- Not done: eval with `--tools mcp` (needs Groq judge quota).

From M4 (details: docs/milestones/M4-fault-injection-and-eval.md, results eval/results/flash-lite-t0.1/):
- 10 scenarios in `faults/scenarios/*.yaml`; check one with `make inject F=<id>` (no LLM).
  Eval: `caffeinate -i make eval N=<name>` (~85 min, resumable); `make report N=<name>`;
  compare: `uv run python -m eval.report eval/results/A eval/results/B`.
- ALWAYS run long jobs under `caffeinate -i` (the Mac sleeps after 1 min; the stack freezes).
- Judge = Groq gpt-oss-120b; its free cap is 200k tokens/DAY (~50 judgments). PENDING:
  `uv run python -m eval.run --name flash-lite-t0.1 --rejudge` to regrade all 50 runs with
  JUDGE_REV 2. Status 2026-12-17: 3/50 regraded (saved in the working copy's results.jsonl, NOT
  committed; 2 of the 3 flipped correct->partial). Finish, then `make report N=flash-lite-t0.1`,
  commit results.jsonl + report.md, and update the numbers in the M4 doc §7 and README.
- Findings to act on: agent finds the service (100%) but stops at the symptom (db_lock 0/5,
  memory_leak 1/5, payment_errors 2/5, cpu_hog 2/5); confidence uncalibrated (Brier 0.39).
  Next experiments listed in M4 doc §7 (prompt v2, temperature, other providers).
- The services now have fault hooks (ChaosController, BUGGY_VERSIONS, HOLD_DB_CONNECTION_...),
  `cpus: 2`, alerts HighMemoryUsage/HighCpuUsage; the health tool shows heap/CPU/GC.

From M3 (details: docs/milestones/M3-tools-and-agent-loop.md):
- Agent: `agent/agent.py` `investigate(alert, llm, registry, max_steps, max_tokens, temperature,
  runs_dir, on_step)` -> `RunRecord` (diagnosis, stop_reason, steps, tokens, wall_time_s).
  Final answer = `submit_diagnosis` tool. Runs saved to `agent/runs/<id>.json` (git-ignored).
- Tools: `agent/tools/` (`ALL_TOOLS`, `ToolRegistry`, `ToolContext(settings, http, now)`).
- CLI: `make investigate A=HighLatency S=gateway-service`.
- `Diagnosis.root_cause_service` exists for M4's service_correct score.
- QUOTA: gemini-3.5-flash free tier = 20 requests/DAY (5/min). Default is now
  gemini-3.5-flash-lite; its daily cap is unknown. Use `LLM_MIN_INTERVAL_SECONDS=12`. The M4 eval
  (~300 calls) may need a Groq key or paid key: check quota before starting a 50-run eval, and
  make the eval resumable (skip runs already recorded).
- Fault knob payment `PUT :8092/admin/fault` is NOT recorded in deploy history (it's a live
  change); to simulate a deploy use `scripts/deploy.sh`.

Facts from M2 the M3 tools depend on (details: docs/milestones/M2-demo-system.md):
- `make up` / `make down` / `make urls`. Docker Desktop must be running (`open -a Docker`).
  Host ports: gateway 8090, order 8091, payment 8092, Prometheus 9090, Loki 3100,
  Jaeger 16686, Grafana 3001, Postgres 5433. Inside Docker every service is on 8080.
- Prometheus: label `service` (from scrape config) on every series; also `application`,
  `version`. Key metrics: `http_server_requests_seconds_{count,bucket}` (exclude
  `uri=~"/actuator.*"`), `http_client_requests_seconds_bucket`, `hikaricp_connections_*`,
  `tomcat_threads_busy_threads`, `jvm_memory_used_bytes{area="heap"}`,
  `resilience4j_circuitbreaker_state{name,state}`, `process_cpu_usage`, `up{job="services"}`.
  Alerts API: `GET /api/v1/alerts`.
- Loki (logs via OTLP): stream labels `service_name`, `service_instance_id`,
  `deployment_environment`; structured metadata `trace_id`, `span_id`, `severity_text`,
  `detected_level`. Example: `{service_name="order-service"} | detected_level="error"`.
- Jaeger 2.23: the legacy `/api/traces` is GONE. Use `/api/v3/services` and
  `/api/v3/traces?query.service_name=…&query.start_time_min=RFC3339&query.start_time_max=…`
  (OTLP JSON: result.resourceSpans[].scopeSpans[].spans[]). Actuator scrapes also create
  spans; filter by operation (e.g. `POST /api/orders`).
- Deploy history: `deploys/history.jsonl` (git-ignored, written by `scripts/deploy.sh`).
- Fault knobs: payment `PUT :8092/admin/fault {delayMs, failureRate}`; env via deploy:
  PAYMENT_DELAY_MS, PAYMENT_FAILURE_RATE, DB_POOL_SIZE, DB_CONNECTION_TIMEOUT_MS,
  PAYMENT_URL, PAYMENT_TIMEOUT_MS, ORDER_TIMEOUT_MS, TOMCAT_MAX_THREADS.

Open items carried forward from M1 (see docs/milestones/M1-first-llm-call.md §8):
- The owner's `.env` (2026-12-17): LLM_PROVIDER=GEMINI, LLM_MODEL blank (-> gemini-3.5-flash-lite),
  LLM_MIN_INTERVAL_SECONDS=12, GEMINI and GROQ keys set. Never edit `.env` yourself.
- Groq: default model openai/gpt-oss-120b (llama-3.3 retired). Free tier is tokens-per-minute
  limited (429 + ~24s waits); run with `LLM_PROVIDER=GROQ LLM_MIN_INTERVAL_SECONDS=2`. It
  calibrates worse on weak evidence (D-038). Use it as the backup/comparison provider in M4.
- M4: compare temperature 0.1 vs 1.0 for Gemini 3.x (D-018); check confidence calibration
  (agent said 1.00 on both M3 runs); compare flash-lite vs flash/other providers (D-035).

## Language split

- **Python 3.12**: everything AI: `agent/`, `mcp_servers/`, `eval/`, `faults/`, Slack bot
  (planned at `agent/slack/`).
- **Java 17 + Spring Boot 3 + Maven**: the 3 demo services in `services/`
  (gateway-service -> order-service -> payment-service). They are what breaks.
- The halves only talk over the network (HTTP, Prometheus/Loki/Jaeger APIs). Python
  never imports Java and vice versa.

## Layout

```
pyproject.toml, uv.lock   one Python project at the ROOT; `agent/` is the package
agent/                    config.py, llm/ (interface, gemini, groq, retry, pacing, call_log,
                          fake, factory), models.py, diagnose_v1.py (M1), tools/ (5 tools +
                          registry), agent.py (loop), investigate.py (CLI), runs/ (ignored)
examples/                 4 hand-written incidents for diagnose_v1 (alert + 20 log lines)
services/                 3 Spring Boot services (Maven, shared Dockerfile, `make java-test`)
infra/                    docker-compose.yml, env/ (defaults), runtime/ (deploy overrides, ignored),
                          prometheus/, otel-collector/, grafana/, load/k6.js
scripts/                  deploy.sh/.py, generate_dashboards.py
deploys/                  history.jsonl (runtime, git-ignored)
faults/                   scenarios/*.yaml, scenario.py, actions.py, inject.py (M4)
eval/                     run.py, judge.py, score.py, report.py, baseline.md, results/<name>/ (M4)
mcp_servers/              common.py, observability/, deploys/ (M5, read-only), remediation/ (M6)
tests/                    pytest, no live LLM
docs/milestones/          one explanation doc per milestone (MN-<slug>.md)
docs/demo.md, resume.md   3-minute demo talk track; resume bullets with sources (M7)
docs/DECISIONS.md         decision log: why this, why not that
```

## Commands

```bash
make install   # uv sync -> .venv with Python 3.12
make test      # uv run pytest
make lint      # ruff check + ruff format --check (same as CI)
make format    # auto-fix
make up/down   # docker compose -f infra/docker-compose.yml (exists from M2)
UV_PYTHON=3.12 uv run python -m agent.diagnose_v1 examples/db_timeout.json   # live LLM call
# every LLM call is logged to logs/llm_calls.jsonl (git-ignored)
```

## Code rules (from the owner's plan; do not break them)

- Small readable modules, type hints, docstrings.
- **No LangChain / LlamaIndex / agent frameworks.** The agent loop is hand-written.
- All LLM calls go through one `LLMClient` interface; provider chosen by `LLM_PROVIDER`
  (GEMINI, GROQ, ANTHROPIC, OPENAI). Keys come from `.env` via `agent.config`, never code.
- Every network call has a timeout and a clear error.
- pytest tests for anything that does not need a live LLM (use a `FakeLLMClient`).
- Each milestone ends with: files created + how they fit together, and an explanation
  for the owner.

## Steps at the end of each milestone (required)

1. Code + tests; `make lint` and `make test` pass.
2. Check the milestone's "Done when" criteria on the real machine; report honestly
   what passed and what was not verified.
3. Write `docs/milestones/MN-<slug>.md` using the same structure as
   `docs/milestones/M0-project-setup.md`: goal, what was built, concepts explained for a
   beginner, **Mermaid diagrams** (architecture/flow/sequence as fits), walkthrough of
   each file, how to run/verify, what breaks if you remove X, interview questions.
4. Append new decisions to `docs/DECISIONS.md` (format: context, decision,
   alternatives rejected and why, consequences). Never rewrite old decisions; if one is
   reversed, add a new entry that supersedes it.
5. Update **Status** above and the "Next step" line. Update root README status line.
6. Commit with message `Milestone N: <topic>` (no Co-Authored-By trailer) and push to `origin main`
   (https://github.com/Amoghprakash2k4/AI-OnCall-Pilot). Then check CI.

## Environment problems (read before running anything)

- **Git root:** this folder has its own `.git`. The home directory `/Users/amoghp` is ALSO
  a git repo (origin = Kirana-Register). Always run git from this folder; never commit
  from the home repo.
- **Python version:** the owner's shell exports `UV_PYTHON=/usr/local/bin/python3` (3.13). The
  Makefile and CI force `UV_PYTHON=3.12`. When running uv by hand, prefix
  `UV_PYTHON=3.12`.
- **Commit identity:** this repo's LOCAL git config is `Amoghprakash2k4 <143121631+Amoghprakash2k4@users.noreply.github.com>`
  (set 2026-12-17 at the owner's request; history was rewritten from the old work identity, backup
  branch `backup/before-author-rewrite`, local only). Do not change it.
- **No Claude attribution:** the owner asked that Claude not appear as a contributor. Never add
  `Co-Authored-By: Claude` (or similar) trailers to commits or PRs in this repo.
- **Untracked leftovers:** an old Gradle Spring Initializr skeleton (`build.gradle`,
  `src/`, `gradlew`, ...) and a stray `.en` file sit in the root, untracked. Never
  stage them; stage files by explicit path, not `git add .`. The owner may delete them.
- `gh` CLI is installed but not authenticated; GitHub Actions status can be read from
  the public API (`api.github.com/repos/Amoghprakash2k4/AI-OnCall-Pilot/actions/runs`).
- Never print `.env` contents or API keys.

## Milestone specs (summary; the owner has the full prompts)

**M1: first LLM call.** `agent/llm/base.py` (abstract `LLMClient.generate(system,
messages, tools, response_schema) -> LLMResponse` with text, tool_calls, input/output
tokens, latency_ms); `agent/llm/gemini.py` (google-genai SDK), `agent/llm/groq.py`
(OpenAI-compatible API), `agent/llm/factory.py`; retries with exponential backoff on 429/5xx, 60s
timeout, clear free-tier rate-limit error; `agent/models.py` (`Alert`, `Diagnosis` with
category enum bad_deploy/db_slow/downstream_failure/resource_exhaustion/config_error/
unknown, confidence 0-1, evidence, suggested_fix, fix_risk low/medium/high);
`agent/diagnose_v1.py` (SRE system prompt, only use given evidence, "unknown" + low
confidence when weak, JSON validated by Pydantic, one retry with the validation error);
`examples/` with 3 incidents (alert + 20 log lines) and CLI
`python -m agent.diagnose_v1 examples/db_timeout.json`; log every call to
`logs/llm_calls.jsonl`; tests with `FakeLLMClient`. Explain: messages, tokens,
temperature, JSON mode, the system prompt, invalid-JSON handling.

**M2: demo system.** 3 Spring Boot services (Resilience4j timeouts + circuit
breaker), OTel Java agent traces, Micrometer metrics, JSON logs with traceId/spanId,
`GET /version` from `VERSION` env; `infra/docker-compose.yml` with Postgres, Prometheus,
Grafana (dashboard per service), Loki (via OTel Collector, Promtail is EOL), Jaeger, OTel Collector; alert rules
HighErrorRate/HighLatency/ServiceDown; `deploys/history.jsonl` + `scripts/deploy.sh`;
k6/Locust load ~20 req/s.

**M3: tools + agent loop.** **M4: fault injection + eval (10 scenarios x 5 runs, LLM
judge).** **M5: MCP servers (read-only), `--tools=local|mcp`.** **M6: remediation server
with allow-list, approval, idempotency, audit log; SQLite checkpoints; Slack Bolt Socket
Mode; RCA drafts; fix_resolved eval.** **M7: README, GIF, Mermaid architecture, demo
script, resume numbers.**
