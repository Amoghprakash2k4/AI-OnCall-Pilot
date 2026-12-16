"""Retry wrapper: exponential backoff on 429 / 5xx / timeouts, for any provider.

It wraps another LLMClient and has the same interface (the "decorator" pattern), so
callers don't know retries exist. Adapters stay simple: they translate errors, and
this one place decides what to do about them.

Backoff with jitter: wait base * 2^(attempt-1) seconds (1, 2, 4, 8 ...), capped at
max_delay, times a random factor in [0.5, 1.0]. The doubling gives an overloaded or
rate-limited provider time to recover; the random factor stops many clients that
failed together from all retrying at the same instant.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, ToolSpec
from agent.llm.errors import LLMRateLimitError, LLMTransientError

log = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]


class RetryingLLMClient(LLMClient):
    """Retries transient failures of `inner`; passes everything else straight through."""

    def __init__(
        self,
        inner: LLMClient,
        max_attempts: int = 4,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        sleep: Sleep = asyncio.sleep,  # tests pass a fake so they don't really wait
    ) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep

    def _delay(self, attempt: int, error: LLMTransientError) -> float:
        backoff = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        backoff *= random.uniform(0.5, 1.0)
        # If the provider said how long to wait, never wait less than that.
        if error.retry_after is not None:
            backoff = max(backoff, min(error.retry_after, self.max_delay * 2))
        return backoff

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        for attempt in range(1, self.max_attempts + 1):
            try:
                return await self.inner.generate(
                    system, messages, tools, response_schema, temperature
                )
            except LLMTransientError as error:
                if attempt == self.max_attempts:
                    if isinstance(error, LLMRateLimitError):
                        raise LLMRateLimitError(
                            f"{self.provider} rate limit still hit after {attempt} attempts. "
                            "On a free tier this means the per-minute or per-day quota is used "
                            "up: wait a minute (or until tomorrow for daily limits), or switch "
                            "LLM_PROVIDER in .env. Last error: "
                            f"{error}",
                            provider=error.provider,
                            status_code=error.status_code,
                            retry_after=error.retry_after,
                        ) from error
                    raise
                delay = self._delay(attempt, error)
                log.warning(
                    "%s call failed (%s), attempt %d/%d; retrying in %.1fs",
                    self.provider,
                    type(error).__name__,
                    attempt,
                    self.max_attempts,
                    delay,
                )
                await self._sleep(delay)
        raise AssertionError("unreachable: loop always returns or raises")
