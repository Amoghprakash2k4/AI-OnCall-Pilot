import pytest

from agent.llm.base import Message
from agent.llm.errors import LLMRateLimitError, LLMRequestError, LLMServerError
from agent.llm.fake import FakeLLMClient
from agent.llm.retry import RetryingLLMClient


class FakeSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make(script: list, attempts: int = 4) -> tuple[RetryingLLMClient, FakeLLMClient, FakeSleep]:
    inner, sleep = FakeLLMClient(script), FakeSleep()
    return RetryingLLMClient(inner, max_attempts=attempts, sleep=sleep), inner, sleep


async def test_retries_transient_errors_then_succeeds() -> None:
    client, inner, sleep = make([LLMRateLimitError("429"), LLMServerError("503"), "ok"])
    response = await client.generate("sys", [Message.user("hi")])
    assert response.text == "ok"
    assert len(inner.calls) == 3
    assert len(sleep.delays) == 2
    assert 0.5 <= sleep.delays[0] <= 1.0 and 1.0 <= sleep.delays[1] <= 2.0  # doubles


async def test_honours_retry_after() -> None:
    client, _, sleep = make([LLMRateLimitError("429", retry_after=17), "ok"])
    await client.generate("sys", [Message.user("hi")])
    assert sleep.delays == [17]


async def test_rate_limit_gives_up_with_clear_message() -> None:
    client, inner, _ = make([LLMRateLimitError("429")] * 3, attempts=3)
    with pytest.raises(LLMRateLimitError, match="rate limit still hit after 3 attempts"):
        await client.generate("sys", [Message.user("hi")])
    assert len(inner.calls) == 3


async def test_does_not_retry_request_errors() -> None:
    client, inner, sleep = make([LLMRequestError("bad key")])
    with pytest.raises(LLMRequestError):
        await client.generate("sys", [Message.user("hi")])
    assert len(inner.calls) == 1 and sleep.delays == []


def test_gemini_retry_delay_from_message_text() -> None:
    from agent.llm.gemini import _retry_delay_seconds

    assert _retry_delay_seconds("Quota exceeded ... Please retry in 36.81449877s.") == 36.81449877
    assert _retry_delay_seconds([{"@type": "RetryInfo", "retryDelay": "17s"}]) == 17
    assert _retry_delay_seconds("no hint here") is None


async def test_pacing_spaces_out_calls() -> None:
    import time

    from agent.llm.pacing import PacedLLMClient

    client = PacedLLMClient(FakeLLMClient(["a", "b", "c"]), min_interval_seconds=0.1)
    start = time.monotonic()
    for _ in range(3):
        await client.generate("s", [Message.user("q")])
    assert time.monotonic() - start >= 0.2  # 3 calls -> at least 2 gaps
