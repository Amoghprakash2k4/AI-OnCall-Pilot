"""A scripted LLMClient for tests: no network, no key, fully predictable.

Give it the replies you want, in order. Each item is an LLMResponse, a plain string
(shorthand for a text reply), or an exception to raise. It records every call so tests
can check what the code sent to the "model".
"""

from dataclasses import dataclass, field

from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, ToolSpec


@dataclass
class RecordedCall:
    system: str
    messages: list[Message]
    tools: list[ToolSpec] | None
    response_schema: type[BaseModel] | None
    temperature: float


@dataclass
class FakeLLMClient(LLMClient):
    script: list[LLMResponse | str | Exception]
    provider: str = "FAKE"
    model: str = "fake-model"
    calls: list[RecordedCall] = field(default_factory=list)

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        # Copy the list: callers keep appending to theirs, and we want a snapshot.
        self.calls.append(RecordedCall(system, list(messages), tools, response_schema, temperature))
        if not self.script:
            raise AssertionError(f"FakeLLMClient: no scripted reply for call #{len(self.calls)}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return LLMResponse(
                text=item,
                input_tokens=100,
                output_tokens=50,
                provider=self.provider,
                model=self.model,
            )
        return item
