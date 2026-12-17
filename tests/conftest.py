"""Shared test fixtures."""

import pytest

from agent.models import Alert

# Every variable Settings reads. Cleared per test so the developer's .env/shell never
# leaks into tests.
SETTINGS_ENV = [
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_TIMEOUT_SECONDS",
    "LLM_MAX_ATTEMPTS",
    "LLM_LOG_PATH",
    "LLM_MIN_INTERVAL_SECONDS",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "PROMETHEUS_URL",
    "LOKI_URL",
    "JAEGER_URL",
    "SLACK_BOT_TOKEN",
    "SLACK_APP_TOKEN",
    "SLACK_CHANNEL_ID",
    "SLACK_APPROVER_IDS",
    "INCIDENT_DB_PATH",
    "DEPLOY_HISTORY_PATH",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SETTINGS_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def alert() -> Alert:
    return Alert(
        name="HighLatency",
        service="gateway-service",
        severity="critical",
        started_at="2026-12-16T10:04:00Z",
        description="p99 latency 9.2s",
    )
