"""Logging wrapper: append every LLM call to a JSONL file (one JSON object per line).

Why log everything? LLM output is not repeatable. When a diagnosis is wrong you need to
see exactly what the model was sent and what it said, and the token counts tell you
what each call cost. JSONL is easy to append to, `grep`, `jq`, and load into pandas.

The file can contain log lines from your services, so it lives in logs/ (git-ignored).
API keys are never part of a request body here, so they never reach this file.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, Stopwatch, ToolSpec
from agent.llm.errors import LLMError


class LoggingLLMClient(LLMClient):
    """Records each call to `inner` (success or failure) as one line in `path`."""

    def __init__(self, inner: LLMClient, path: Path) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.path = path

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        record: dict = {
            "ts": datetime.now(UTC).isoformat(),
            "provider": self.provider,
            "model": self.model,
            "temperature": temperature,
            "system": system,
            "messages": [m.model_dump(exclude_defaults=True) for m in messages],
            "tools": [t.name for t in tools or []],
            "response_schema": response_schema.__name__ if response_schema else None,
        }
        watch = Stopwatch()
        try:
            response = await self.inner.generate(
                system, messages, tools, response_schema, temperature
            )
        except LLMError as error:
            record |= {
                "error": f"{type(error).__name__}: {error}",
                "latency_ms": watch.elapsed_ms,
            }
            self._write(record)
            raise
        record |= {
            "response": response.text,
            "tool_calls": [c.model_dump() for c in response.tool_calls],
            "stop_reason": response.stop_reason,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "latency_ms": response.latency_ms,
        }
        self._write(record)
        return response

    def _write(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
