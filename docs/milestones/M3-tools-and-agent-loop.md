# Milestone 3: Tools and the agent loop

> **Goal:** the model decides what to investigate, our code runs the queries, and the
> loop repeats until it has an answer.
> **Status:** done 2026-12-17. Done-when passed live: payment-service slowed by hand →
> the agent named payment-service in **6 of 12 steps**; a second fault (payment-service
> stopped) was diagnosed in **3 steps**.

## 1. What was built, in one paragraph

Five read-only tools (`get_service_health`, `get_recent_deploys`, `get_slow_traces`,
`search_logs`, `query_metrics`) that query Prometheus, Loki, Jaeger and the deploy log and
return **short summaries**. A registry turns them into tool descriptions for the LLM and
runs the calls it asks for, in parallel, turning every failure into a message the model can
read. The hand-written agent loop (`agent/agent.py`) calls the LLM with the tools, runs what
it asks for, feeds back the results, and stops when the model submits a valid diagnosis
through a `submit_diagnosis` tool, or at the step or token limit. Every run is saved step by
step to `agent/runs/<run_id>.json`. CLI: `make investigate A=HighLatency S=gateway-service`.

## 2. Architecture

```mermaid
flowchart TB
    CLI["python -m agent.investigate<br/>--alert HighLatency --service gateway-service"]
    CLI -->|"real alert from<br/>Prometheus /api/v1/alerts"| LOOP

    subgraph LOOP["agent/agent.py: investigate()"]
        direction TB
        L1["messages = [alert as task]"] --> L2["LLM.generate(system, messages, tools)"]
        L2 --> L3{"reply has<br/>tool calls?"}
        L3 -->|"submit_diagnosis<br/>(valid)"| DONE["Diagnosis ✔"]
        L3 -->|"other tools"| L4["registry.call_all()<br/>(parallel)"]
        L4 --> L5["append results<br/>as tool messages"] --> L2
        L3 -->|"no (text only)"| L6["nudge: use a tool<br/>or submit"] --> L2
    end

    subgraph REG["agent/tools/registry.py"]
        T1["get_service_health"]
        T2["get_recent_deploys"]
        T3["get_slow_traces"]
        T4["search_logs"]
        T5["query_metrics"]
    end
    L4 --> REG
    T1 & T5 --> P[(Prometheus)]
    T4 --> LK[(Loki)]
    T3 --> J[("Jaeger /api/v3")]
    T2 --> D[("deploys/history.jsonl")]
    LOOP -. "after every step" .-> RUN[("agent/runs/&lt;id&gt;.json")]
```

## 3. Concepts, explained

### 3.1 Tool use (function calling)
The model cannot run code or make HTTP calls. Tool use is a **protocol**: we describe the tools,
the model asks for one, and we run it.

```mermaid
sequenceDiagram
    participant A as Agent loop (our code)
    participant M as LLM
    participant T as Tool (our code)
    A->>M: system prompt + [alert] + tool specs (name, description, JSON Schema)
    M-->>A: tool_calls: get_slow_traces(service="gateway-service")
    Note over M: the model only ASKS.<br/>It picked the tool and arguments<br/>from the descriptions.
    A->>T: validate args with Pydantic, run with 30s timeout
    T-->>A: "self-time is spent in: payment-service 'POST /charge' 68%…"
    A->>M: same as before + assistant(tool_calls) + tool(result)
    M-->>A: tool_calls: submit_diagnosis({root_cause_service: "payment-service", …})
```

A tool spec has three parts, and the model sees **only these**:
- **name**: `get_slow_traces`
- **description**: the function's docstring. This is a prompt: it tells the model *when*
  the tool is useful ("the best tool for finding WHICH downstream service…").
- **parameters**: the JSON Schema of its Pydantic input model, including `Field`
  descriptions, defaults, limits (`le=30`) and enums (`service` can only be one of the three
  real names, so a typo is impossible).

### 3.2 The agent loop
```mermaid
stateDiagram-v2
    [*] --> AskModel
    AskModel --> RunTools: tool calls
    RunTools --> AskModel: append results
    AskModel --> Nudge: text only, not JSON
    Nudge --> AskModel
    AskModel --> Validate: submit_diagnosis
    Validate --> Done: valid Diagnosis
    Validate --> AskModel: invalid → error as tool result
    AskModel --> LastStep: step = max_steps or tokens ≥ budget
    LastStep --> Done: submit_diagnosis (only tool offered)
    LastStep --> GiveUp: still no valid answer
    AskModel --> GiveUp: LLM error after retries
    GiveUp --> Done: Diagnosis(unknown, confidence 0)
    Done --> [*]
```
- **One step = one LLM call.** `MAX_STEPS=12` bounds cost and time. On the **last step**
  the only tool offered is `submit_diagnosis`, so the model *has* to answer. The loop
  can't end without a diagnosis.
- **Token budget** (`AGENT_MAX_TOKENS`, 200k): when exceeded, the next step becomes the last step.
- **Parallel tools:** when the model asks for several tools in one reply, they run together
  (`asyncio.gather`). In the live run, step 1 made 4 calls in 44 ms total.
- **Errors are data, not crashes:** unknown tool, bad arguments, PromQL syntax error,
  Loki down, timeout or a bug in a tool all become a `tool` message starting with
  `Error:`. The model reads it and tries something else. One bad query never ends an
  investigation.
- **LLM failure** (e.g. quota used up after all retries) ends the run cleanly with
  `stop_reason="llm_error"`, an `unknown` diagnosis, and every step done so far saved.

### 3.3 Why tool outputs must be short
Because the model is stateless (M1 §3.1), **every tool result is re-sent on every later
step**. From the live run:

| Step | Input tokens sent |
|---|---|
| 1 | 2,540 |
| 2 | 2,918 |
| 3 | 3,658 |
| 4 | 4,745 |
| 5 | 5,034 |
| 6 | 5,275 |

Total input: 24,170 tokens for 6 steps. Raw data would explode this: 500 log lines ≈ 40k
tokens; one Jaeger query ≈ 1.5 MB of JSON. With raw outputs the run would hit the free-tier
token limits by step 3, cost 50× more, and the model would do worse. Facts buried in
long text get missed (sometimes called "lost in the middle"). So each tool **summarizes**:

| Tool | Raw data | What the model gets |
|---|---|---|
| query_metrics | ~60 points × N series | per series: last / avg / min / max + 8-point trend; top 10 series |
| search_logs | up to 500 lines | lines grouped by template (numbers masked), count, first/last time, one example + trace id |
| get_slow_traces | 100 traces × ~15 spans | p50/p99, error count, where self-time goes across the slowest 20%, top 5 traces with their top-3 self-time spans and error spans |
| get_service_health | 9 PromQL queries | 5-6 lines: up, version, uptime, rate, 5xx, p99, outgoing calls, breakers, DB pool |

And a hard cap: any result over 4,000 characters is truncated by the registry.

**Self-time** is what makes the trace tool work. A gateway span lasting 1.52 s doesn't
mean the gateway is slow: it's waiting for its children. Self-time = duration minus
children, so the time is attributed to the span actually doing the work:
`payment-service 'POST /charge' 1.51s`.

### 3.4 The final answer is a tool call
Gemini can't combine "JSON mode" with tools (M1 open item). So the answer is a tool:
`submit_diagnosis`, whose parameter schema **is** the `Diagnosis` schema. Same three
layers as M1: schema shown, provider follows it, Pydantic validates. An invalid submission
gets the validation error back as the tool result. That happened live: the model added a
made-up field `expensive`, `extra="forbid"` rejected it, and the next step was valid.

`Diagnosis` gained `root_cause_service` (where the fault *originates*). M4 scores it.

### 3.5 Provider details the loop depends on
- **Gemini 3 thought signatures:** Gemini attaches an encrypted signature to each function
  call and rejects the next request if it isn't sent back with that call.
  `ToolCall.provider_metadata` carries it (base64) through our provider-neutral messages.
- **Free-tier quotas** (found the hard way): `gemini-3.5-flash` allows **20 requests per
  day** and 5 per minute. A run uses 3-8 requests. Hence: default model
  **gemini-3.5-flash-lite** (separate quota, about 10× faster per step), the
  `PacedLLMClient` wrapper (`LLM_MIN_INTERVAL_SECONDS=12`), and parsing Gemini's
  "Please retry in 36.8s" hint so retries wait long enough.

```
create_llm_client() -> RetryingLLMClient      retries 429 / 5xx / timeouts (honours retry hints)
                         └─ PacedLLMClient     ≥ LLM_MIN_INTERVAL_SECONDS between calls
                              └─ LoggingLLMClient    each attempt -> logs/llm_calls.jsonl
                                   └─ GeminiClient | GroqClient
```

## 4. Walkthrough of one full run, and where the model decided

Fault: `PUT /admin/fault {"delayMs":1500}` on payment-service. Alert: HighLatency on
gateway-service (p99 1.78 s). Model: gemini-3.5-flash-lite. Record:
`agent/runs/20261217-082837-320570.json` (git-ignored).

| Step | The model decided to… | It got back (key line) | Why that's a good move |
|---|---|---|---|
| 1 | check health of **all three** services + deploys, in parallel | all UP, no 5xx; p99 1.78 s on all three; "No deploys in the last 30m" | Broad and cheap first. Rules out "service down" and "bad deploy" at once. Same p99 everywhere suggests the bottom of the chain. |
| 2 | look at the gateway's **slow traces** + payment **error logs** | "self-time is spent in: payment-service 'POST /charge' 68%"; no error logs | **The key decision:** follow the alert down the call chain. The trace tool points straight at payment. |
| 3 | trace **payment-service** itself + p99 per service over 15 min | payment self-time 99%; payment p99 trend `0.058 → 1.78` | Confirms with a second, independent source (metrics) *and* finds when it started. |
| 4 | read payment-service **warn** and **info** logs | `WARN Simulated processing delay changed: 50ms -> 1500ms`; `500x charge ok … in 1501ms` | Looks for the trigger, and finds it. |
| 5 | submit, with an invented field `expensive` | `Error: … Extra inputs are not permitted` | Our validation caught it. |
| 6 | resubmit, corrected | `Diagnosis accepted.` | |

Result: `root_cause_service=payment-service`, `downstream_failure`, evidence citing the
trace self-time and the warn log, 6 steps, 24k input / 0.7k output tokens, 62 s (most of it
waiting out the 12 s pacing).

Second run, payment-service **stopped**, alert HighErrorRate on gateway (99% 5xx):
step 1 health shows `payment-service: DOWN (up=0)`; step 2 error logs show order's
"Could not reach payment-service" and the gateway's open circuit breaker; step 3
submits `downstream_failure` / payment-service, explaining the two-hop cascade. 26 s.

Third run, same slowdown fault, **Groq gpt-oss-120b** (`LLM_PROVIDER=GROQ`, no code change):
right service (payment-service) in 9 steps, but `config_error` instead of
`downstream_failure`. It made one tool call per step (no parallelism), hit Groq's
tokens-per-minute limit on most steps (~24 s waits, handled by the retry wrapper), and cited
the earlier *rollback* deploy as evidence: a real misreading for M4's judge to catch.

The first attempt (gemini-3.5-flash) was also right in direction, but it spent steps 5-8
hunting for a config change it had already effectively proven, then ran out of daily quota.
That led to prompt rule 6 ("as soon as two independent pieces of evidence agree, submit")
and the quota changes above.

## 5. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `agent/tools/base.py` | `ToolContext` (settings, http client, clock: all injectable), `ToolError`, `Tool`, `ServiceName` enum, formatting helpers | Tools can't be faked in tests |
| `agent/tools/prometheus.py` | Instant/range query client; PromQL errors → `ToolError` with Prometheus's message | — |
| `agent/tools/metrics.py` | `query_metrics` (series summaries), `get_service_health` (9 queries in parallel) | No metrics view |
| `agent/tools/logs.py` | `search_logs`: LogQL build (escaped, case-insensitive), grouping by template | No logs view |
| `agent/tools/traces.py` | `get_slow_traces`: OTLP JSON parse, span tree, self-time, error spans, aggregate | Can't find *which* downstream span is slow |
| `agent/tools/deploys.py` | `get_recent_deploys`: reads the JSONL history | Misses "what changed?" |
| `agent/tools/registry.py` | Specs from docstrings + schemas; validate → run with timeout → truncate; never raises; `call_all` in parallel | One bad call would crash the run |
| `agent/tools/__init__.py` | `ALL_TOOLS` list (the order shown to the model) | — |
| `agent/agent.py` | System prompt, `submit_diagnosis`, the loop, limits, run record | The milestone |
| `agent/investigate.py` | CLI: real alert from Prometheus, live step printing, summary | — |
| `agent/llm/pacing.py` | Spaces LLM calls for free-tier rate limits | 429s mid-run |
| `agent/llm/base.py` (changed) | `ToolCall.provider_metadata` | Gemini 3 rejects multi-step tool conversations |
| `agent/llm/gemini.py` (changed) | Thought signatures round trip; merges consecutive user turns; parses "retry in Xs" | — |
| `agent/models.py` (changed) | `Diagnosis.root_cause_service` | M4 can't score the service |
| `services/…/PaymentClient.java`, `OrderClient.java` (changed) | Timeout logs now say "Connect timed out" vs "Read timed out" | Misleading evidence for the agent |
| `tests/test_tools.py` | Every tool against fake backends (MockTransport) | |
| `tests/test_registry.py` | Spec generation, all failure kinds, truncation, parallelism | |
| `tests/test_agent.py` | Loop order, parallel calls, tool errors, invalid submit, step limit, token budget, nudge, give-up, LLM failure | |

## 6. How to run

```bash
make up                                       # the demo system (M2)
# slow payment-service by hand (no deploy, so no deploy record)
curl -X PUT localhost:8092/admin/fault -H 'Content-Type: application/json' \
     -d '{"delayMs":1500,"failureRate":0.0}'
# wait ~90s for HighLatency to fire: http://localhost:9090/alerts
make investigate A=HighLatency S=gateway-service
jq '.steps[] | {step, calls: [.tool_calls[].name]}' agent/runs/<run_id>.json
# undo
curl -X PUT localhost:8092/admin/fault -H 'Content-Type: application/json' \
     -d '{"delayMs":50,"failureRate":0.0}'
```
Recommended `.env` for the Gemini free tier: `LLM_MODEL=` (blank → gemini-3.5-flash-lite),
`LLM_MIN_INTERVAL_SECONDS=12`.

## 7. Known gaps

- **Confidence is uncalibrated:** 1.00 on both correct runs. M4 will measure whether
  confidence predicts correctness.
- **Two runs prove the loop, not the accuracy.** M4 runs 10 fault types × 5.
- **Free-tier capacity is the bottleneck for M4** (~300 LLM calls). Flash-Lite's daily
  quota is unknown until we hit it; a Groq key or a paid key may be needed for the full eval.
- Tool outputs say "last 2m" / "last 15m" relative to *now*. For an old alert the agent
  must pass a larger `minutes_back`. The task message tells it how long ago the alert started.

## 8. Try this to learn

1. **Tool descriptions are prompts.** Delete the docstring of `get_slow_traces` and
   rerun the latency scenario. Watch the model stop using it or misuse it, and the step count
   rise.
2. **Why short outputs matter.** Set `MAX_OUTPUT_CHARS` to 400 (too short): the trace
   summary gets cut and the model loses its key clue. Then think about the opposite.
3. **Errors as feedback.** Ask for `query_metrics` with broken PromQL in a FakeLLM test
   and read the error the model would receive.
4. Compare `LLM_MODEL=gemini-3.5-flash` vs flash-lite on the same fault: steps, tokens, time.

## 9. Interview questions this milestone prepares you for

- **"Walk me through your agent loop."** Model call with tool specs, then parallel tool
  execution, then results appended, repeat. Stops on a validated `submit_diagnosis`, the
  step limit (last step offers only the submit tool), the token budget, or an LLM error
  (clean `unknown`). Show the state diagram.
- **"Why not LangChain?"** The loop is ~150 lines. I control the prompts, limits, error
  handling and logging, and I can show every message the model saw (the run record).
- **"How do you keep context small?"** Tools summarize (grouping, self-time, series
  stats) and the registry hard-caps output. Show the input-tokens-per-step table.
- **"What happens when a tool fails?"** The error text goes back to the model as the tool
  result. Example: a PromQL syntax error comes back as Prometheus's own message, and the
  model fixes its query.
- **"What surprised you?"** Free-tier quotas (20 requests/day) shaped the design:
  pacing, honouring retry hints, the model choice, and clean failure.

## 10. Decisions made in this milestone

[`docs/DECISIONS.md`](../DECISIONS.md), entries D-030 to D-037.
