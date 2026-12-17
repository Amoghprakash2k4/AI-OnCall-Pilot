# Milestone 1: First LLM call with structured output

> **Goal:** give the model an alert and some log lines, get back a diagnosis as
> validated JSON.
> **Status:** done 2026-12-16. Gemini verified live on 4/4 examples. Groq verified with a
> mocked HTTP server only (no Groq key yet; see §9).

## 1. What was built, in one paragraph

A provider-neutral LLM layer (`agent/llm/`): one `LLMClient` interface, a Gemini
adapter (official `google-genai` SDK), a Groq adapter (raw HTTP to its OpenAI-compatible
API), a retry wrapper (exponential backoff on 429/5xx/timeouts), a logging wrapper (every
call to `logs/llm_calls.jsonl`), and a factory that picks the provider from `.env`. On
top of it, `agent/diagnose_v1.py` sends an alert plus numbered log lines with an SRE
system prompt, gets JSON back, validates it against the `Diagnosis` Pydantic model, and
retries once with the validation errors if it is invalid. 43 offline tests.

## 2. Architecture

```mermaid
flowchart TB
    CLI["python -m agent.diagnose_v1 examples/X.json"] --> D["diagnose_v1.run_diagnosis()"]
    D -->|"system prompt + user message<br/>response_schema=Diagnosis"| F

    subgraph F["create_llm_client()  (agent/llm/factory.py)"]
        direction TB
        R["RetryingLLMClient<br/>backoff on 429 / 5xx / timeout"] --> L["LoggingLLMClient<br/>append to logs/llm_calls.jsonl"]
        L --> P{"LLM_PROVIDER"}
        P -->|GEMINI| G["GeminiClient<br/>google-genai SDK"]
        P -->|GROQ| Q["GroqClient<br/>httpx → OpenAI-format API"]
    end

    G --> GA[(Gemini API)]
    Q --> QA[(Groq API)]
    D -->|"reply text"| V{"Pydantic:<br/>Diagnosis.model_validate_json"}
    V -->|valid| OUT["Diagnosis"]
    V -->|invalid, 1st time| D
    V -->|invalid, 2nd time| ERR["DiagnosisError"]
```

Each box does one job. The wrappers have **the same interface** as the thing they wrap
(the decorator pattern), so `diagnose_v1` does not know retries or logging exist.

```mermaid
classDiagram
    class LLMClient {
        <<abstract>>
        provider: str
        model: str
        generate(system, messages, tools, response_schema, temperature) LLMResponse
    }
    class GeminiClient
    class GroqClient
    class FakeLLMClient { script; calls }
    class RetryingLLMClient { inner; max_attempts }
    class LoggingLLMClient { inner; path }
    LLMClient <|-- GeminiClient
    LLMClient <|-- GroqClient
    LLMClient <|-- FakeLLMClient
    LLMClient <|-- RetryingLLMClient
    LLMClient <|-- LoggingLLMClient
    RetryingLLMClient o-- LLMClient : wraps
    LoggingLLMClient o-- LLMClient : wraps
    class LLMResponse { text; tool_calls; input_tokens; output_tokens; latency_ms; stop_reason }
    class Message { role; content; tool_calls; tool_call_id; name }
    LLMClient ..> Message
    LLMClient ..> LLMResponse
```

## 3. LLM concepts, explained for a beginner

### 3.1 What an LLM API call is
An LLM is a function: **text in → text out**. One API call = one HTTP POST containing:

| Part | What it is | In our code |
|---|---|---|
| **System prompt** | Standing instructions: role, rules, output format. The model gives it extra weight. | `SYSTEM_PROMPT` in `diagnose_v1.py` |
| **Messages** | The conversation so far, each with a role: `user` (input), `assistant` (model's earlier replies), `tool` (tool results, M3) | `Message` in `llm/base.py` |
| **Parameters** | temperature, output format, tools | `generate(..., temperature, response_schema, tools)` |

**The model is stateless.** It remembers nothing between calls. To "continue a
conversation" you send the **whole** history again every time. That is why the repair
retry sends `[user, assistant(bad reply), user(errors)]`: the model only knows its earlier
mistake because we send it back.

### 3.2 Tokens and the context window
Models read and write **tokens**, chunks of about 4 characters of English (`HikariPool`
might be 3 tokens). Everything is measured in tokens:

- **Cost**: priced per million input tokens and output tokens.
- **Rate limits**: free tiers cap requests/minute and tokens/minute or per day.
- **Context window**: max input + output per call (Gemini 3.5 Flash: ~1M tokens).
- **Latency**: output is generated one token at a time, so more output means slower replies.

Our runs: **~2,500 input tokens** per incident (alert + 20 lines + schema) and
**1,200-2,300 output tokens**. The output is much larger than the ~300-token JSON because
Gemini 3.5 **thinks** first: it writes hidden reasoning tokens that you are billed
for but never see. We add them to `output_tokens` so the count reflects what you pay for.

That is also why we cap log input (`MAX_LOG_LINES=200`, `MAX_LINE_CHARS=500`): a stack
trace with 300 frames is thousands of tokens of noise. In M3 this becomes a central design rule:
tool outputs must be short.

### 3.3 Temperature, and why the same prompt gives different answers
At each step the model computes a probability for every possible next token, then
**samples** one. Temperature reshapes those probabilities:

```mermaid
flowchart LR
    P["next-token probabilities<br/>db_slow 0.70 · resource_exhaustion 0.25 · unknown 0.05"]
    P -->|"temperature ≈ 0"| A["almost always 'db_slow'<br/>(repeatable)"]
    P -->|"temperature ≈ 1"| B["sometimes 'resource_exhaustion'<br/>(varied)"]
```

Diagnosis is analysis, so we want the most likely reading, consistently: **temperature
0.1**. Even at 0, answers can still vary slightly (provider-side batching and
floating-point effects), so the eval in M4 runs each case 5 times.

Note: Google's guidance for Gemini 3-family models is to keep temperature at the default
1.0, because low values can degrade reasoning. Our 4/4 results at 0.1 look fine, but this
is a real open question. M4 should compare 0.1 vs 1.0 on the full eval (see D-018).

### 3.4 Structured output: three layers of protection
We need JSON a program can trust, not prose. We use three layers:

```mermaid
flowchart LR
    A["1. Schema in the prompt<br/>(works with every provider)"] --> B["2. Provider JSON mode<br/>Gemini: schema-constrained<br/>Groq: valid-JSON only"] --> C["3. Pydantic validation<br/>(the only real guarantee)"] --> D{valid?}
    D -->|no| E["repair retry once,<br/>showing the exact errors"]
    D -->|yes| F[Diagnosis]
```

1. **Schema in the prompt.** `Diagnosis.model_json_schema()` is pasted into the user
   message, including the `description` of every field. **Field descriptions are
   instructions the model reads** ("at most 0.3 when category is unknown").
2. **JSON mode.** Gemini's `response_json_schema` *constrains decoding*: the model
   can only emit tokens that keep the output valid for the schema. Groq's `json_object`
   mode only guarantees syntactically valid JSON, not our fields.
3. **Pydantic validation.** Range checks (`0 ≤ confidence ≤ 1`), enums, no extra keys
   (`extra="forbid"`). Only this step lets the rest of the code trust the data.

### 3.5 What happens when the model returns invalid JSON
```mermaid
sequenceDiagram
    participant D as diagnose_v1
    participant M as Model
    D->>M: system + [user: alert, logs, schema]
    M-->>D: {"confidence": 1.7, ...}
    D->>D: Pydantic → ValidationError: confidence ≤ 1
    D->>M: system + [user, assistant: its bad reply, user: "- confidence: Input should be ≤ 1"]
    M-->>D: {"confidence": 0.85, ...}
    D->>D: valid → Diagnosis (attempts=2)
    Note over D: If the 2nd reply is invalid too → DiagnosisError.<br/>Never loop forever: each retry costs tokens and time.
```
Why show the exact errors? Models fix a specific, quoted mistake much more reliably
than a vague "try again". Why only one retry? If it fails twice, the prompt or schema
is the problem, and more retries just burn quota.

Groq has a special case: in JSON mode, Groq itself rejects non-JSON output with HTTP 400
`json_validate_failed`. The adapter turns that back into a normal reply, so this same
repair path handles it.

### 3.6 Rate limits, retries and backoff
Free tiers allow only a few requests per minute. HTTP **429** = "slow down". Our
`RetryingLLMClient`:

| Error | Retry? | Why |
|---|---|---|
| 429 rate limit | yes | the quota refills over time |
| 5xx server error | yes | the provider's problem, often brief |
| timeout (60 s) | yes | could be a slow moment |
| 400/401/403/404 | **no** | bad request, key or model name: retrying cannot fix it |

Wait times: 1 s, 2 s, 4 s ... (doubling, capped at 30 s), times a random factor of 0.5-1.0
(**jitter**, so many clients don't retry at the same instant). If the provider says how
long to wait (`Retry-After` header, Gemini `retryDelay`), we never wait less than that.
After the last attempt you get a message that says what to do: wait, or switch
`LLM_PROVIDER`.

The SDK's own retries are **disabled** (`HttpRetryOptions(attempts=1)`). Otherwise the
two layers multiply: 4 × 4 = 16 attempts for one call.

### 3.7 Hallucination
When the evidence is thin, a model tends to produce a plausible-sounding cause anyway.
That is **hallucination**. Defences in this milestone: rule 1 ("only the evidence
given"), rule 2 (cite line numbers, so claims are checkable), and rule 4 (an honest
"unknown" beats a wrong confident answer). The `weak_evidence` example tests this, and the
model correctly said `unknown` at 0.30. M4 measures it properly.

## 4. The system prompt, line by line

| Line(s) | Purpose |
|---|---|
| "You are a senior Site Reliability Engineer doing first-response triage…" | **Role.** Points the model at the SRE knowledge it learned in training (Hikari, circuit breakers, lock waits). |
| "…gateway-service -> order-service -> payment-service (order-service also uses Postgres)" | **Topology.** Without it the model cannot reason about "upstream vs downstream". |
| "using ONLY the alert and the numbered log lines" | Scopes the task; first anti-hallucination line. |
| Rule 1: only evidence given; say what's missing in `suggested_fix` | Anti-hallucination, and gives the model a legitimate place to put "I'd need X". |
| Rule 2: cite line numbers | Makes every claim **checkable**. M4 can verify that citations exist. |
| Rule 3: the alerting service is often not the cause | The most common triage mistake. In 3 of 4 examples the alert fires on the gateway. |
| Rule 4: weak evidence → `unknown`, ≤ 0.3 | **Calibration**: confidence should mean something. |
| Rule 5: ≥ 0.8 only if several lines agree | Same: stops the model from defaulting to 0.95. (It still often says 0.95; see §8.) |
| Rule 6: category definitions | The enum names alone are ambiguous. Is pool exhaustion `db_slow` or `resource_exhaustion`? The definitions decide it: if the DB caused it, `db_slow`. |
| "Reply with a single JSON object … no markdown" | Output format; `parse_diagnosis` still strips ```` ``` ```` fences in case it doesn't comply. |

## 5. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `agent/llm/base.py` | `Message`, `ToolCall`, `ToolSpec`, `LLMResponse`, abstract `LLMClient` | Every caller would be tied to one provider's types |
| `agent/llm/errors.py` | `LLMError` hierarchy; transient vs request errors | Retry logic would need to know each SDK's exceptions |
| `agent/llm/gemini.py` | Message/tool/response/error translation for Gemini | No Gemini |
| `agent/llm/groq.py` | Same for Groq via raw HTTP (OpenAI format) | No Groq; also the template for an OpenAI adapter |
| `agent/llm/retry.py` | Backoff wrapper | First 429 on the free tier kills the run |
| `agent/llm/call_log.py` | JSONL logging wrapper | You can't see why a diagnosis was wrong |
| `agent/llm/factory.py` | Picks provider from `LLM_PROVIDER`, stacks the wrappers | Switching providers means editing code |
| `agent/llm/fake.py` | Scripted client for tests | Tests would need network, keys and luck |
| `agent/models.py` | `Alert`, `Diagnosis`, enums; schema + validation | No output contract |
| `agent/diagnose_v1.py` | Prompt, parse, repair retry, CLI | The milestone itself |
| `agent/config.py` (changed) | `LLM_MODEL` optional with per-provider defaults; timeout, attempts, log path | Switching provider would also need a model change |
| `examples/*.json` | 4 incidents: alert + 20 log lines + expected answer | Nothing to run on |
| `tests/test_*.py` | 43 tests (diagnose, retry, call log, Groq via MockTransport, Gemini conversion, factory, models, config) | Regressions go unnoticed |

## 6. How to run

```bash
make test                                            # 43 passed, no network
uv run python -m agent.diagnose_v1 examples/db_timeout.json
uv run python -m agent.diagnose_v1 examples/weak_evidence.json
LLM_PROVIDER=GROQ uv run python -m agent.diagnose_v1 examples/bad_deploy.json  # needs GROQ_API_KEY
tail -1 logs/llm_calls.jsonl | python3 -m json.tool  # the full prompt and reply
```
(With uv by hand, prefix `UV_PYTHON=3.12`; see CLAUDE.md.)

## 7. Results (live, Gemini 3.5 Flash, temperature 0.1, 2026-12-16)

| Example | Expected | Got | Confidence | Attempts | Tokens in / out | Time |
|---|---|---|---|---|---|---|
| db_timeout | db_slow | **db_slow** ✅ | 0.95 | 1 | 2692 / 1245 | 41.8 s |
| payment_downstream | downstream_failure | **downstream_failure** ✅ | 0.95 | 1 | 2564 / 2024 | 12.8 s |
| bad_deploy | bad_deploy | **bad_deploy** ✅ | 0.95 | 1 | 2518 / 1170 | 22.2 s |
| weak_evidence | unknown | **unknown** ✅ | 0.30 | 1 | 2461 / 2281 | 13.7 s |

4 runs on hand-written data don't measure accuracy. M4 does that properly.

## 8. Known gaps and observations

- **Groq verified live on 2026-12-17** (after M3): `llama-3.3-70b-versatile` was retired
  (clear 404 message), so the default became `openai/gpt-oss-120b` (D-038). bad_deploy was
  correct in 2.8 s; weak_evidence got a confident `downstream_failure` (0.78) instead of
  `unknown`. Provider switching works with no code change.
- **Confidence is not well calibrated.** It's 0.95 on every confident answer. M4 will
  check whether confidence predicts correctness.
- **Fix risk is debatable.** For db_timeout the model suggested killing a Postgres backend
  process and rated it `low`. A human might say `medium`. M4's judge scores fixes.
- **Latency is 13-42 s per call**, mostly hidden thinking. Acceptable for an incident
  (a human takes minutes), but in the M3 agent loop that's 12 steps × ~15 s.
  Options for later: a smaller model or a thinking budget.
- **Gemini 3 "thought signatures" (needed in M3).** With tools, Gemini 3 models return a
  signature with each function call that must be sent back in the next request. Our
  `Message` type does not carry it yet. Add a provider-data field in M3.

## 9. Try this to learn

1. **Hallucination.** Delete rule 1 and rule 4 from `SYSTEM_PROMPT`, run
   `weak_evidence.json` a few times. Does it start naming a confident cause?
2. **Temperature.** Run `--temperature 1.0` five times on `db_timeout.json`. Does the
   category or wording change?
3. **Field descriptions are prompts.** Remove the `description` on `confidence` in
   `models.py` and compare the confidence values.
4. **Read the log.** `tail -1 logs/llm_calls.jsonl | python3 -m json.tool` shows
   exactly what the model saw.

## 10. Interview questions this milestone prepares you for

- **"How do you get reliable structured output from an LLM?"** Three layers: schema in
  the prompt, provider JSON/schema mode, and Pydantic validation as the actual guarantee,
  plus one repair retry that shows the model its exact validation errors. Never an
  unbounded retry loop.
- **"How do you stop the model from making things up?"** Restrict it to the given evidence,
  require line-number citations so claims are checkable, make "unknown" an explicitly
  acceptable answer, and measure it with a weak-evidence test case.
- **"How do you deal with rate limits?"** Normalize provider errors into transient vs
  permanent, exponential backoff with jitter for transient ones only, honour
  `Retry-After`, disable SDK retries so the layers don't multiply, and a clear final
  error.
- **"How would you add a new provider?"** Write one adapter that translates
  messages/tools/responses/errors, add one branch in the factory. Callers don't change.

## 11. Decisions made in this milestone

[`docs/DECISIONS.md`](../DECISIONS.md), entries D-011 to D-019.
