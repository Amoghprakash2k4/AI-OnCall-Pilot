# Decision log

Every design choice in this project: the context, what was chosen, what was rejected and
why. Entries are never rewritten. If a decision changes, a new entry supersedes the old one.

Format: **Context** (the problem) · **Decision** · **Alternatives rejected** · **Consequences** (cost of the choice).

| ID | Milestone | Decision |
|---|---|---|
| D-001 | M0 | Python for the AI part, Java for the demo services |
| D-002 | M0 | No agent framework (no LangChain/LlamaIndex) |
| D-003 | M0 | One `LLMClient` interface, provider chosen by config |
| D-004 | M0 | uv as the Python tool |
| D-005 | M0 | One `pyproject.toml` at the repo root, `agent/` as the package |
| D-006 | M0 | pydantic-settings + SecretStr for config |
| D-007 | M0 | ruff for lint and format |
| D-008 | M0 | Makefile as the command entry point |
| D-009 | M0 | Maven for the Spring Boot services |
| D-010 | M0 | Gemini free tier as the default provider |
| D-011 | M1 | Async `LLMClient` with our own message/tool types |
| D-012 | M1 | Retries and logging as wrappers around the adapters |
| D-013 | M1 | Our own retry policy; SDK retries disabled |
| D-014 | M1 | Groq via raw httpx, not an SDK |
| D-015 | M1 | Structured output: schema in prompt + JSON mode + Pydantic + one repair retry |
| D-016 | M1 | Numbered log lines and cited evidence |
| D-017 | M1 | `LLM_MODEL` optional, with a default per provider |
| D-018 | M1 | Default Gemini model is gemini-3.5-flash, temperature 0.1 (supersedes D-010's model) |
| D-019 | M1 | A fourth, weak-evidence example |

---

## D-001: Python for the AI part, Java for the demo services
**Context.** The project has two halves: an AI agent (new territory) and services that
break (familiar territory).
**Decision.** Python 3.12 for the agent, MCP servers, eval harness and Slack bot. Java 17
+ Spring Boot for the three demo services.
**Alternatives rejected.**
- *All Java (Spring AI / LangChain4j).* The Java LLM ecosystem trails Python: provider
  SDKs, the MCP SDK and nearly all agent examples are Python-first. It would mean
  learning LLMs and fighting thin docs at the same time.
- *All Python (FastAPI demo services).* That would throw away the owner's strongest
  skill. Spring Boot with Resilience4j, HikariCP and Tomcat thread pools fails in
  realistic ways (pool exhaustion, circuit breakers opening), and those are the faults worth diagnosing.
**Consequences.** Two toolchains (uv + Maven), but they only meet over the network, so
neither builds or tests the other.

## D-002: No agent framework
**Context.** LangChain, LlamaIndex, CrewAI etc. offer ready-made agent loops.
**Decision.** Write the loop by hand: call model → run tools → append results → repeat.
**Alternatives rejected.**
- *LangChain.* Many layers of abstraction hide the loop, the prompts, and the token
  counts. When it misbehaves you debug the framework, not your agent. It also defeats
  the project's purpose: being able to explain the loop in an interview.
**Consequences.** ~100 more lines to write. In exchange: full control of prompts,
retries, step limits and logging, and every line can be explained.

## D-003: One `LLMClient` interface, provider chosen by config
**Context.** Free tiers have rate limits and change often. Gemini may throttle, Groq
may be faster, and Claude may be needed for the final eval.
**Decision.** All model calls go through `LLMClient.generate(...)`. `LLM_PROVIDER` picks
the implementation through a factory.
**Alternatives rejected.**
- *Call one SDK directly everywhere.* Switching providers would mean a rewrite.
- *LiteLLM (a universal proxy).* Convenient, but it's another dependency that hides
  provider differences (tool-call formats, JSON modes) that we want to see and handle.
**Consequences.** Each provider needs a small adapter that maps its formats to ours.
The eval can compare providers with no code change, which is a good interview point.

## D-004: uv as the Python tool
**Decision.** uv for Python installs, virtualenvs, dependencies and the lockfile.
**Alternatives rejected.**
- *pip + venv + requirements.txt.* No real lockfile, so installs drift over time and
  you manage three tools by hand.
- *Poetry.* Works, but it's slower, it doesn't install Python itself, and its dependency
  resolution has been painful.
**Consequences.** Contributors need uv installed (one command). The shell's global
`UV_PYTHON=3.13` overrides `.python-version`, so the Makefile and CI force
`UV_PYTHON=3.12`.

## D-005: One `pyproject.toml` at the root, `agent/` as the package
**Context.** The plan said "set up a Python project in agent/". But `mcp_servers/` (M5)
must reuse the agent's tool code, and `eval/` and `faults/` call the agent.
**Decision.** One Python project at the repo root. `agent/` is an importable package,
and tests live in `tests/`.
**Alternatives rejected.**
- *`agent/pyproject.toml`.* Then `python -m agent.diagnose_v1` from the root doesn't
  work, and mcp_servers/eval would have to install the agent as a dependency or
  copy its code.
- *uv workspace with several packages.* Correct for a big monorepo, but overkill
  for one developer.
**Consequences.** One `.venv` for all Python code. If the MCP servers ever need to ship
separately, they can be split into a workspace later.

## D-006: pydantic-settings + SecretStr for config
**Decision.** A typed `Settings` class, validated at startup. Keys are `SecretStr`, read
in one method that raises a clear error naming the missing variable.
**Alternatives rejected.**
- *`os.getenv` scattered through the code.* No types and no validation. A typo becomes a
  `None` that crashes far from its cause.
- *python-dotenv alone.* It loads the file but doesn't validate or type-convert.
- *Require all four keys.* That forces four accounts just to run tests. Keys are optional,
  and only the active provider's key is checked, when it's needed.
**Consequences.** One place to see every setting. pydantic is used everywhere anyway
(LLM output validation in M1), so there's nothing new to learn.

## D-007: ruff for lint and format
**Alternatives rejected.** *black + flake8 + isort*: three tools, three configs, and much
slower. ruff implements the same rules in one fast binary.

## D-008: Makefile as the command entry point
**Decision.** `make install/test/lint/format/up/down`.
**Alternatives rejected.** *justfile* is nicer but requires installing `just`. *Shell
scripts* aren't discoverable. Make is already on every Mac/Linux machine and is what
reviewers expect to type.

## D-009: Maven for the Spring Boot services
**Context.** An empty Gradle (Spring Boot 4.2) skeleton existed in the folder. The plan
said Maven and Spring Boot 3.
**Decision.** Maven, one folder per service under `services/`, Spring Boot 3.x.
**Alternatives rejected.**
- *Gradle.* Faster incremental builds, but that doesn't matter for three small services.
  `pom.xml` is declarative and easy to read in an interview, and most OpenTelemetry Java
  agent and Spring Boot Docker examples use Maven.
- *Spring Boot 4.* Newer, but Resilience4j/OTel examples and docs mostly target 3.x.
  We avoid being early adopters on the part that isn't the point of the project.
**Consequences.** The Gradle skeleton is unused (left untracked in the folder).

## D-010: Gemini free tier as the default provider
**Decision.** `LLM_PROVIDER=GEMINI`, `LLM_MODEL=gemini-2.5-flash` by default.
**Alternatives rejected.** *Paid Claude/OpenAI from day one.* That costs money while
iterating. Groq stays as the second free provider, to handle Gemini rate limits and to prove
the provider switch works.
**Consequences.** Free-tier limits (requests/minute and per day) will bite during the
50-run eval in M4. The client needs backoff, and the eval may need pacing or a paid
key for the final numbers.

## D-011: Async `LLMClient` with our own message/tool types
**Context.** M3 runs several tool calls in parallel and M6 serves Slack events. Both
are async. Each provider has its own message and tool formats.
**Decision.** `async def generate(system, messages, tools, response_schema, temperature)`
using our own `Message`, `ToolCall`, `ToolSpec`, `LLMResponse` Pydantic models.
Adapters translate in both directions.
**Alternatives rejected.**
- *Synchronous interface.* Simpler for M1, but M3 would need a rewrite to run tools
  in parallel.
- *Pass provider types around (e.g. Gemini `Content`).* The agent loop, logs and
  tests would all depend on one SDK, and switching providers would touch everything.
**Consequences.** The adapters do some translation work (e.g. Gemini merges consecutive tool
results into one turn). Added `temperature` to the plan's signature because diagnosis
needs to control it.

## D-012: Retries and logging as wrappers around the adapters
**Decision.** `RetryingLLMClient(LoggingLLMClient(GeminiClient))`, all implementing
`LLMClient` (the decorator pattern), assembled in `factory.py`.
**Alternatives rejected.**
- *Retry/log inside each adapter.* Duplicated in every provider, and easy to get
  slightly different.
- *The `tenacity` library.* Good library, but 40 lines of our own code are easier to
  explain and test (injectable `sleep`) than another dependency's decorator options.
**Consequences.** Logging sits *inside* retrying, so every attempt (including 429s) is
logged. Adapters only translate and raise our error types.

## D-013: Our own retry policy; SDK retries disabled
**Context.** google-genai can retry by itself.
**Decision.** `HttpRetryOptions(attempts=1)` in the Gemini client. Our wrapper retries
429/5xx/timeouts with exponential backoff + jitter, honours provider-given delays, and
never retries 4xx request errors.
**Alternatives rejected.** *Both layers retrying*: 4 × 4 = 16 attempts per call, with
delays hidden from our logs. *SDK retries only*: then each provider behaves differently.
**Consequences.** One retry policy and one place to tune it (`LLM_MAX_ATTEMPTS`).

## D-014: Groq via raw httpx, not an SDK
**Decision.** POST to `https://api.groq.com/openai/v1/chat/completions` with httpx.
**Alternatives rejected.** *groq SDK / openai SDK with base_url.* Fine choices, but they
hide the HTTP exchange this project wants to show. Raw httpx also lets tests use
`httpx.MockTransport` as a fake server.
**Consequences.** We parse the OpenAI format ourselves (~60 lines). The same code becomes
the OpenAI adapter later with a different base URL.

## D-015: Structured output: schema in prompt + JSON mode + Pydantic + one repair retry
**Decision.** Put the `Diagnosis` JSON Schema in the prompt, turn on the provider's JSON
mode, validate with Pydantic (`extra="forbid"`, ranges, enums). On failure, retry
**once** with the model's bad reply and the exact validation errors.
**Alternatives rejected.**
- *Trust native schema mode alone.* Groq's JSON mode doesn't enforce our schema, and
  even constrained decoding doesn't check our business rules.
- *Parse free text with regex.* Fragile.
- *Retry until valid.* Unbounded cost. If two tries fail, the prompt is wrong.
- *Force a "submit_diagnosis" tool call instead of JSON mode.* Works, but it mixes up two
  concepts in M1. May be revisited in M3, where the agent already uses tools.
**Consequences.** The schema costs ~600 input tokens per call. Gemini cannot combine
JSON mode with tools, so in M3 the final answer will need a different mechanism.

## D-016: Numbered log lines and cited evidence
**Decision.** Log lines are sent as `[1] ...`, `[2] ...`. Each evidence item must cite one.
Lines are capped at 200 (most recent kept) × 500 chars.
**Alternatives rejected.** *Raw unnumbered logs*: the evidence can't be checked, and
models paraphrase loosely. *No caps*: one big stack trace fills the context window and the
rate-limit budget.
**Consequences.** M4 can automatically check that cited lines exist and say what is
claimed. That's a cheap hallucination check.

## D-017: `LLM_MODEL` optional, with a default per provider
**Context.** M1's "Done when" requires switching providers with no code change. With a
fixed `LLM_MODEL=gemini-…`, switching to Groq sent a Gemini model name to Groq.
**Decision.** `LLM_MODEL` blank → `DEFAULT_MODELS[LLM_PROVIDER]`.
**Consequences.** Switching is a one-line `.env` change. Setting `LLM_MODEL` explicitly
still wins, so it must match the provider.

## D-018: Default Gemini model is gemini-3.5-flash, temperature 0.1
**Context.** Supersedes the model part of D-010. On 2026-12-16 the API returned 404
"gemini-2.5-flash is no longer available to new users".
**Decision.** `gemini-3.5-flash` (listed by the API for this key; 4/4 correct on the
examples). Temperature 0.1 for diagnosis.
**Alternatives rejected.** *gemini-3.5-flash-lite* (suggested by the error): cheaper and
faster, a candidate for the many small calls in M3. To be compared in M4. *Pro models*:
lower free-tier limits.
**Open question.** Google advises keeping Gemini 3-family models at temperature 1.0,
because lower values can hurt reasoning. M4 must run the eval at 0.1 and 1.0 and decide
with data.
**Consequences.** Calls take 13-42 s and use 1-2k output tokens, mostly hidden "thinking".

## D-019: A fourth, weak-evidence example
**Decision.** Besides the three requested incidents, add `weak_evidence.json`: a mild
latency alert with no clear cause. Expected answer: `unknown`, low confidence.
**Why.** The plan's success criterion is "sensible diagnoses". An agent that always
names a cause looks good on the three clear examples and fails in production. This
case checks the "say unknown" rule, and it is the M1 version of the
`noisy_but_healthy` scenario in M4.
