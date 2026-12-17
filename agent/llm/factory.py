"""Builds the configured LLMClient. The only place that knows which providers exist.

    create_llm_client() -> RetryingLLMClient     retries 429 / 5xx / timeouts
                            └─ PacedLLMClient     spaces calls (LLM_MIN_INTERVAL_SECONDS > 0)
                                 └─ LoggingLLMClient    each attempt -> logs/llm_calls.jsonl
                                      └─ GeminiClient | GroqClient    talks to the provider

Logging sits inside retrying on purpose: every attempt, including failed ones, is
logged, so you can see the 429s you hit.
"""

from agent.config import LLMProvider, Settings, get_settings
from agent.llm.base import LLMClient
from agent.llm.call_log import LoggingLLMClient
from agent.llm.errors import LLMRequestError
from agent.llm.pacing import PacedLLMClient
from agent.llm.retry import RetryingLLMClient


def create_provider_client(settings: Settings) -> LLMClient:
    """The bare provider adapter, without retries or logging."""
    provider = settings.llm_provider
    key = settings.api_key_for(provider)  # clear error if the key is missing
    if provider is LLMProvider.GEMINI:
        # Imported here so the Groq path works without loading Google's SDK.
        from agent.llm.gemini import GeminiClient

        return GeminiClient(key, settings.model_name, settings.llm_timeout_seconds)
    if provider is LLMProvider.GROQ:
        from agent.llm.groq import GroqClient

        return GroqClient(key, settings.model_name, settings.llm_timeout_seconds)
    raise LLMRequestError(
        f"LLM_PROVIDER={provider.value} is configured but its adapter is not written yet. "
        "Implemented: GEMINI, GROQ. Add agent/llm/<provider>.py and register it here.",
        provider=provider.value,
    )


def create_llm_client(settings: Settings | None = None) -> LLMClient:
    """The client the app should use: provider adapter + logging + retries."""
    settings = settings or get_settings()
    client = create_provider_client(settings)
    client = LoggingLLMClient(client, settings.llm_log_path)
    if settings.llm_min_interval_seconds > 0:
        client = PacedLLMClient(client, settings.llm_min_interval_seconds)  # paces retries too
    return RetryingLLMClient(client, max_attempts=settings.llm_max_attempts)
