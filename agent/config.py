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

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(StrEnum):
    """Which LLM backend the agent talks to. Changing this needs no code changes."""

    GEMINI = "GEMINI"
    GROQ = "GROQ"
    ANTHROPIC = "ANTHROPIC"
    OPENAI = "OPENAI"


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
    llm_model: str = Field(default="gemini-2.5-flash", min_length=1)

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

    @model_validator(mode="after")
    def _strip_empty_keys(self) -> "Settings":
        """Treat `GEMINI_API_KEY=` (blank, as in .env.example) the same as unset."""
        for field in _KEY_FIELD.values():
            value: SecretStr | None = getattr(self, field)
            if value is not None and not value.get_secret_value().strip():
                setattr(self, field, None)
        return self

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
