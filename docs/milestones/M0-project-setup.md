# Milestone 0: Project setup

> **Goal:** an empty but runnable repo with the LLM provider switch in place.
> **Status:** done 2026-12-16 · commit `4727aa5` · CI green.

## 1. What was built, in one paragraph

A Python 3.12 project managed by **uv**, with one settings class (`agent/config.py`)
that reads every configurable value (which LLM to use, API keys, Prometheus/Loki/Jaeger
URLs) from a `.env` file, a template for that file (`.env.example`), a `Makefile` for
the common commands, a GitHub Actions CI pipeline that lints and tests every push, and the
folder layout for all later milestones. No AI code yet. This milestone sets up the base
the later milestones build on.

## 2. The big picture: where M0 sits

```mermaid
flowchart LR
    subgraph Python["Python 3.12 (the AI part)"]
        CFG["agent/config.py<br/>✅ M0"]
        LLM["agent/llm/*<br/>M1"]
        AG["agent/agent.py<br/>M3"]
        MCP["mcp_servers/*<br/>M5"]
        EV["eval/ + faults/<br/>M4"]
        SL["Slack bot<br/>M6"]
    end
    subgraph Java["Java 17 Spring Boot (what breaks)"]
        GW[gateway-service] --> OS[order-service] --> PS[payment-service]
    end
    subgraph Obs["Observability (M2)"]
        P[(Prometheus)]
        L[(Loki)]
        J[(Jaeger)]
    end
    CFG --> LLM --> AG
    AG --> MCP --> Obs
    Java -- metrics/logs/traces --> Obs
    EV --> AG
    SL --> AG
```

Everything later reads its settings through `config.py`, which is why it comes first.

## 3. Concepts, explained for a beginner

### 3.1 uv: the Python package manager
uv does the jobs of several older tools: `pyenv` installs Python versions, `venv`
creates isolated environments, `pip` installs packages and `pip-tools` pins versions.
It is written in Rust and is 10–100× faster than pip.

- `pyproject.toml` lists what you **want** (`pydantic>=2.14`).
- `uv.lock` records exactly what you **got** (`pydantic==2.14.4` + hashes of every
  transitive dependency). Commit it: CI and anyone cloning get byte-identical installs.
- `.venv/` is the isolated environment. It is not committed; `uv sync` recreates it.

### 3.2 pydantic-settings: typed configuration
You declare settings as a class with types. On creation it looks up each field:

```mermaid
flowchart TD
    A["Settings() created"] --> B{"Env var set?<br/>e.g. LLM_PROVIDER"}
    B -- yes --> V
    B -- no --> C{"In .env file?"}
    C -- yes --> V
    C -- no --> D["Use default in class"] --> V
    V{"Valid for the type?<br/>(enum, URL, float > 0)"}
    V -- yes --> OK["Settings object ready"]
    V -- no --> ERR["ValidationError at startup<br/>(names the bad field)"]
```

Real environment variables win over `.env`. That lets CI or Docker override a
value without editing files. The point of validating early: `LLM_PROVIDER=GEMNI` fails
**immediately at startup** with a clear message, instead of failing later inside an LLM call.

### 3.3 SecretStr: keys that don't leak into logs
`gemini_api_key: SecretStr` prints as `SecretStr('**********')`. Logging the whole
settings object, an exception traceback, or a debug print will not show the key. The
real value is read in exactly one place, `api_key_for()`, by calling
`.get_secret_value()`.

### 3.4 Why API keys must never be committed
```mermaid
flowchart LR
    K["Key in code"] --> C[git commit] --> H["Stored in history forever<br/>(deleting it later does not remove it)"]
    H --> P[push to GitHub] --> S["Bots scan public repos<br/>within minutes"] --> X["Your quota/bill used,<br/>account flagged"]
```
The only fix after a leak is to **rotate the key**, meaning revoke it and create a new one.
Prevention: keys live only in `.env`, `.env` is in `.gitignore`, and `.env.example`
(committed) shows which variables exist without their values.

### 3.5 lru_cache on get_settings()
`@lru_cache(maxsize=1)` means the first call builds `Settings()` and later calls return
the same object. `.env` is read once per process, and every module sees the same config.
Tests call `get_settings.cache_clear()` to reset it.

### 3.6 ruff: linter and formatter
One tool that replaces flake8 (finds bugs and style problems), isort (sorts imports), and
black (formats code). Rules enabled: `E,F` (errors, undefined names), `I` (imports),
`B` (common bugs, e.g. a mutable default argument), `UP` (modern syntax), `SIM`
(simpler code).

### 3.7 CI with GitHub Actions
```mermaid
sequenceDiagram
    participant You
    participant GitHub
    participant Runner as Actions runner (ubuntu)
    You->>GitHub: git push
    GitHub->>Runner: start .github/workflows/ci.yml
    Runner->>Runner: checkout + install uv
    Runner->>Runner: uv sync --locked (fails if uv.lock is stale)
    Runner->>Runner: ruff check · ruff format --check
    Runner->>Runner: pytest
    Runner-->>GitHub: ✅ / ❌
    GitHub-->>You: status on the commit
```
CI runs the same commands as `make lint` and `make test`, so "passes on my machine"
and "passes in CI" mean the same thing.

## 4. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `pyproject.toml` | Project metadata, dependencies, pytest + ruff config, build config (`packages = ["agent"]`) | Nothing installs; `import agent` fails in tests |
| `uv.lock` | Exact pinned versions | Installs drift; CI `--locked` fails |
| `.python-version` | Pins 3.12 for uv | uv may pick another Python |
| `agent/config.py` | `LLMProvider` enum, `Settings`, `api_key_for()`, `get_settings()` | Every later module that needs a URL/key has nowhere to read it from |
| `.env.example` | Template of every variable | New clones don't know what to set |
| `.gitignore` | Ignores `.env*` (except the example), `.venv`, caches, `logs/`, `agent/runs/` | Secrets and junk get committed |
| `Makefile` | `install/test/lint/format/up/down`; forces `UV_PYTHON=3.12` | Longer commands, and your shell's 3.13 gets used |
| `.github/workflows/ci.yml` | Lint + test on every push | No automatic check that `main` works |
| `tests/test_config.py` | 5 tests: defaults, env reading, secret hidden, missing-key error, bad provider rejected | Config regressions go unnoticed |
| `*/README.md` | What each folder will contain | Git doesn't track empty folders, so the layout would vanish |

### Key code in `config.py`

```python
class LLMProvider(StrEnum):          # only these 4 strings are accepted
    GEMINI = "GEMINI"; GROQ = "GROQ"; ANTHROPIC = "ANTHROPIC"; OPENAI = "OPENAI"

class Settings(BaseSettings):
    llm_provider: LLMProvider = LLMProvider.GEMINI
    gemini_api_key: SecretStr | None = None     # optional: only the active provider needs a key
    prometheus_url: AnyHttpUrl = ...            # validated as a URL

    def api_key_for(self, provider=None) -> str:
        # raises: "LLM_PROVIDER is GEMINI but GEMINI_API_KEY is not set. Add it to .env"
```

Why are keys optional and only checked in `api_key_for()`? Because you only need the key
for the provider you are **using**. If all four were required, you'd need four accounts
just to run the tests.

## 5. How to run and verify

```bash
make install            # creates .venv
make lint               # "All checks passed!"
make test               # 5 passed
git check-ignore .env   # prints ".env": it is ignored
UV_PYTHON=3.12 uv run python -c "from agent.config import get_settings; print(get_settings())"
#   -> key shows as SecretStr('**********')
```

"Done when" checklist: ✅ `make test` passes · ✅ CI green on GitHub · ✅ `.env` not in git.

## 6. Try this to learn

1. Set `LLM_PROVIDER=GEMNI` in `.env` and run the one-liner above. Read the error.
2. Remove `SecretStr` (make it `str | None`) and print settings. The key is visible.
   Put it back.
3. Run `export LLM_MODEL=foo` and print settings again. The environment variable beats `.env`.

## 7. Interview questions this milestone prepares you for

- **"How do you manage secrets?"** In `.env`, git-ignored, loaded through typed settings,
  wrapped in `SecretStr` so they never reach logs, read in one place. In production,
  the same `Settings` class reads from environment variables set by a secret manager.
  The code doesn't change.
- **"How do you switch LLM providers?"** One `LLM_PROVIDER` setting, validated as an
  enum; a factory (M1) returns the matching client behind one interface.
- **"Why validate config at startup?"** Fail fast with a clear error, not halfway
  through an incident investigation.

## 8. Decisions made in this milestone

See [`docs/DECISIONS.md`](../DECISIONS.md), entries D-001 to D-010.
