"""The provider-neutral LLM interface. Everything else in the agent talks to this.

Vocabulary (for readers new to LLM APIs):

- **Message**: one turn of a conversation. `user` is input to the model, `assistant`
  is what the model said earlier, `tool` is the result of a tool the model asked us to
  run. The model has no memory between calls: every call sends the whole conversation.
- **System prompt**: standing instructions (role, rules, output format) sent separately
  from the conversation. Models give it extra weight.
- **Tokens**: the units models read and write (~4 characters of English each). You pay
  for, and are rate-limited by, input tokens + output tokens. The context window is
  the maximum input + output tokens per call.
- **Temperature**: randomness when picking the next token. 0 = almost always the most
  likely token (repeatable); 1+ = varied, creative. Diagnosis wants low.
- **Tool call**: instead of answering, the model can return "please run tool X with
  these arguments". Our code runs it and sends the result back as a `tool` message.
"""

import time
from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel, Field

Role = Literal["user", "assistant", "tool"]


class ToolCall(BaseModel):
    """The model asking us to run a tool."""

    id: str  # links the call to its result message; providers require it
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Opaque data a provider needs back on the next request. Gemini 3 attaches an
    # encrypted "thought signature" to function calls; if it isn't returned with the
    # call in the conversation history, the API rejects the request.
    provider_metadata: dict[str, str] = Field(default_factory=dict)


class ToolSpec(BaseModel):
    """A tool described to the model: the model only sees these three fields."""

    name: str
    description: str  # the model reads this to decide WHEN to use the tool
    parameters: dict[str, Any]  # JSON Schema of the arguments


class Message(BaseModel):
    """One conversation turn, in our own format (adapters convert to each provider)."""

    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)  # assistant turns only
    tool_call_id: str | None = None  # tool turns only: which call this answers
    name: str | None = None  # tool turns only: the tool's name

    @classmethod
    def user(cls, content: str) -> "Message":
        return cls(role="user", content=content)

    @classmethod
    def assistant(cls, content: str, tool_calls: list[ToolCall] | None = None) -> "Message":
        return cls(role="assistant", content=content, tool_calls=tool_calls or [])

    @classmethod
    def tool_result(cls, call: ToolCall, content: str) -> "Message":
        return cls(role="tool", content=content, tool_call_id=call.id, name=call.name)


class LLMResponse(BaseModel):
    """What one model call returned, plus what it cost."""

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0  # includes hidden "thinking" tokens where the model bills them
    latency_ms: float = 0.0
    provider: str = ""
    model: str = ""
    stop_reason: str | None = None  # e.g. "STOP", "MAX_TOKENS", "tool_calls"


class LLMClient(ABC):
    """One interface for every provider. Pick an implementation via agent.llm.factory."""

    provider: str
    model: str

    @abstractmethod
    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        """Send one request to the model and return its reply.

        Args:
            system: the system prompt.
            messages: the full conversation so far (the model is stateless).
            tools: tools the model may ask to call; None means plain answer only.
            response_schema: if given, ask the provider for JSON shaped like this model.
                The caller must still validate: "JSON mode" makes valid JSON likely,
                not guaranteed to match every rule (e.g. confidence <= 1).
            temperature: sampling randomness, 0.0-2.0.

        Raises:
            agent.llm.errors.LLMError subclasses, never provider-specific exceptions.
        """


class Stopwatch:
    """Tiny helper so every adapter measures latency the same way."""

    def __init__(self) -> None:
        self._start = time.perf_counter()

    @property
    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self._start) * 1000, 1)
