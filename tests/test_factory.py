import pytest

from agent.config import Settings
from agent.llm.call_log import LoggingLLMClient
from agent.llm.errors import LLMRequestError
from agent.llm.factory import create_llm_client
from agent.llm.gemini import GeminiClient
from agent.llm.groq import GroqClient
from agent.llm.retry import RetryingLLMClient


def settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


@pytest.mark.parametrize(
    ("provider", "key_field", "cls"),
    [("GEMINI", "gemini_api_key", GeminiClient), ("GROQ", "groq_api_key", GroqClient)],
)
def test_provider_switch_needs_no_code_change(provider: str, key_field: str, cls: type) -> None:
    client = create_llm_client(settings(llm_provider=provider, **{key_field: "k"}))
    assert isinstance(client, RetryingLLMClient)
    assert isinstance(client.inner, LoggingLLMClient)
    assert isinstance(client.inner.inner, cls)
    assert client.provider == provider


def test_missing_key_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="GROQ_API_KEY is not set"):
        create_llm_client(settings(llm_provider="GROQ"))


def test_unimplemented_provider() -> None:
    with pytest.raises(LLMRequestError, match="adapter is not written yet"):
        create_llm_client(settings(llm_provider="OPENAI", openai_api_key="k"))
