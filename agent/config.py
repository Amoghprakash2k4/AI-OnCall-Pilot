"""Application settings, loaded from environment variables and the `.env` file.

pydantic-settings reads each field below from an environment variable with the same
name (case-insensitive). If the variable is missing it falls back to `.env`, then to
the default. Values are type-checked on load, so a typo like
`LLM_PROVIDER=GEMNI` fails at startup with a clear error instead of deep inside a
request.

Usage:
    from agent.config import get_settings
    settings = get_settings()
    settings.llm_provider            # LLMProvider.GEMINI
    settings.gemini_api_key          # SecretStr: prints as '**********'
    settings.gemini_api_key.get_secret_value()  # the real key, only where needed
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(StrEnum):
    """Which LLM backend the agent talks to. Changing this needs no code changes."""

    GEMINI = "GEMINI"
    GROQ = "GROQ"
    ANTHROPIC = "ANTHROPIC"
    OPENAI = "OPENAI"


# Model used when LLM_MODEL is not set, so switching LLM_PROVIDER alone is enough.
DEFAULT_MODELS: dict[LLMProvider, str] = {
    LLMProvider.GEMINI: "gemini-3.5-flash-lite",
    LLMProvider.GROQ: "openai/gpt-oss-120b",
    LLMProvider.ANTHROPIC: "claude-sonnet-5-5",
    LLMProvider.OPENAI: "gpt-5-mini",
}

# Which settings field holds the API key for each provider.
_KEY_FIELD: dict[LLMProvider, str] = {
    LLMProvider.GEMINI: "gemini_api_key",
    LLMProvider.GROQ: "groq_api_key",
    LLMProvider.ANTHROPIC: "anthropic_api_key",
    LLMProvider.OPENAI: "openai_api_key",
}


class Settings(BaseSettings):
    """All runtime configuration for the agent. One instance per process."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # unrelated variables in .env (e.g. SLACK_* later) are fine
    )

    # --- LLM ---
    llm_provider: LLMProvider = LLMProvider.GEMINI
    llm_model: str | None = None  # None/blank -> DEFAULT_MODELS[llm_provider]
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_attempts: int = Field(default=4, ge=1, le=10)  # 1 = no retries
    llm_log_path: Path = Path("logs/llm_calls.jsonl")
    # Min seconds between LLM calls; 12 keeps the Gemini free tier (5/min) happy. 0 = off.
    llm_min_interval_seconds: float = Field(default=0.0, ge=0, le=120)

    # SecretStr hides the value in repr/str/logs, so printing settings never leaks a key.
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None

    # --- Observability backends (defaults match the docker-compose stack) ---
    prometheus_url: AnyHttpUrl = AnyHttpUrl("http://localhost:9090")
    loki_url: AnyHttpUrl = AnyHttpUrl("http://localhost:3100")
    jaeger_url: AnyHttpUrl = AnyHttpUrl("http://localhost:16686")

    # --- Network ---
    http_timeout_seconds: float = Field(default=10.0, gt=0)

    # --- Agent (Milestone 3) ---
    deploy_history_path: Path = Path("deploys/history.jsonl")
    agent_max_steps: int = Field(default=12, ge=1, le=50)  # LLM calls per investigation
    agent_max_tokens: int = Field(default=200_000, ge=1_000)  # input+output, all steps
    agent_runs_dir: Path = Path("agent/runs")

    # --- Incidents, approvals, remediation (Milestone 6) ---
    incident_db_path: Path = Path("agent/state/oncall.db")  # SQLite, git-ignored
    remediation_policy_path: Path = Path("mcp_servers/remediation/policy.yaml")
    incident_dir: Path = Path("incidents")  # RCA drafts, git-ignored
    watch_interval_seconds: float = Field(default=15.0, gt=0)  # how often to poll alerts
    verify_timeout_seconds: float = Field(default=420.0, gt=0)  # wait for alerts to clear
    slack_bot_token: SecretStr | None = None  # xoxb-...
    slack_app_token: SecretStr | None = None  # xapp-... (Socket Mode)
    slack_channel_id: str | None = None  # e.g. C0123456789
    # Comma-separated Slack user IDs allowed to approve actions; blank = anyone in the channel.
    slack_approver_ids: str = ""

    @model_validator(mode="after")
    def _strip_empty_keys(self) -> "Settings":
        """Treat `GEMINI_API_KEY=` (blank, as in .env.example) the same as unset."""
        for field in _KEY_FIELD.values():
            value: SecretStr | None = getattr(self, field)
            if value is not None and not value.get_secret_value().strip():
                setattr(self, field, None)
        if self.llm_model is not None and not self.llm_model.strip():
            self.llm_model = None
        for field in ("slack_bot_token", "slack_app_token"):
            value = getattr(self, field)
            if value is not None and not value.get_secret_value().strip():
                setattr(self, field, None)
        if self.slack_channel_id is not None and not self.slack_channel_id.strip():
            self.slack_channel_id = None
        return self

    @property
    def model_name(self) -> str:
        """The model to call: LLM_MODEL if set, else the provider's default."""
        return self.llm_model or DEFAULT_MODELS[self.llm_provider]

    def api_key_for(self, provider: LLMProvider | None = None) -> str:
        """Return the API key for `provider` (default: the configured one).

        Raises:
            ValueError: if the key is not set, naming the exact variable to add.
        """
        provider = provider or self.llm_provider
        field = _KEY_FIELD[provider]
        value: SecretStr | None = getattr(self, field)
        if value is None:
            raise ValueError(
                f"LLM_PROVIDER is {provider.value} but {field.upper()} is not set. "
                f"Add it to .env (see .env.example)."
            )
        return value.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once and reuse them. Tests call `get_settings.cache_clear()`."""
    return Settings()
