"""Tests for agent.config. No network, no real keys."""

import pytest
from pydantic import ValidationError

from agent.config import DEFAULT_MODELS, LLMProvider, Settings


def load(**env: str) -> Settings:
    """Build Settings from explicit values only (ignore any local .env)."""
    return Settings(_env_file=None, **env)


def test_defaults() -> None:
    s = load()
    assert s.llm_provider is LLMProvider.GEMINI
    assert str(s.prometheus_url) == "http://localhost:9090/"
    assert s.gemini_api_key is None


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "GROQ")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    s = Settings(_env_file=None)
    assert s.llm_provider is LLMProvider.GROQ
    assert s.api_key_for() == "gsk-test"


def test_api_key_is_hidden_when_printed() -> None:
    s = load(gemini_api_key="super-secret")
    assert "super-secret" not in repr(s)
    assert "super-secret" not in str(s.gemini_api_key)


def test_missing_key_gives_clear_error() -> None:
    s = load(llm_provider="GEMINI", gemini_api_key="")  # blank counts as unset
    with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
        s.api_key_for()


def test_invalid_provider_rejected() -> None:
    with pytest.raises(ValidationError):
        load(llm_provider="GEMNI")


def test_model_defaults_follow_provider() -> None:
    assert load(llm_provider="GROQ").model_name == DEFAULT_MODELS[LLMProvider.GROQ]
    assert load(llm_provider="GROQ", llm_model="").model_name == DEFAULT_MODELS[LLMProvider.GROQ]
    assert load(llm_model="my-model").model_name == "my-model"
