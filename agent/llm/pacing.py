"""Pacing wrapper: keep at least `min_interval` seconds between the starts of LLM calls.

Free tiers limit requests per minute (Gemini free: 5/min, so one call per 12s). An
agent makes many calls in a row, and retries add more. Waiting a little before each
call is cheaper than hitting the limit and then waiting out a 429.
"""

import asyncio
import time

from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, ToolSpec


class PacedLLMClient(LLMClient):
    def __init__(self, inner: LLMClient, min_interval_seconds: float) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.min_interval = min_interval_seconds
        self._last_start: float | None = None
        self._lock = asyncio.Lock()  # concurrent callers queue up instead of bursting

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        async with self._lock:
            if self._last_start is not None:
                wait = self.min_interval - (time.monotonic() - self._last_start)
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_start = time.monotonic()
        return await self.inner.generate(system, messages, tools, response_schema, temperature)
