"""Groq adapter, calling Groq's OpenAI-compatible REST API directly with httpx.

"OpenAI-compatible" means Groq accepts the same request/response JSON as OpenAI's
/chat/completions endpoint. Many providers copy this format, so this adapter is also
the template for an OpenAI adapter later. We use plain httpx instead of an SDK so the
exact HTTP request is visible: a POST with model, messages, temperature, tools.

OpenAI-format notes:
- The system prompt is just the first message, with role "system".
- Tool calls come back as `tool_calls` with arguments as a JSON *string*.
- JSON mode = `response_format: {"type": "json_object"}`. It guarantees syntactically
  valid JSON, but NOT that it matches our schema: the schema is in the prompt, and
  Pydantic validates the result. The prompt must contain the word "JSON".
"""

import json
from typing import Any

import httpx
from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, Stopwatch, ToolCall, ToolSpec
from agent.llm.errors import (
    LLMError,
    LLMRateLimitError,
    LLMRequestError,
    LLMServerError,
    LLMTimeoutError,
)

PROVIDER = "GROQ"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class GroqClient(LLMClient):
    """LLMClient for Groq (fast inference of open models, free tier)."""

    provider = PROVIDER

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: float = 60.0,
        base_url: str = GROQ_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,  # tests inject a fake server
    ) -> None:
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_seconds,
            transport=transport,
        )

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *to_openai_messages(messages)],
            "temperature": temperature,
        }
        if tools:
            body["tools"] = [to_openai_tool(t) for t in tools]
        elif response_schema is not None:
            body["response_format"] = {"type": "json_object"}

        watch = Stopwatch()
        try:
            resp = await self._http.post("/chat/completions", json=body)
        except httpx.TimeoutException as e:
            raise LLMTimeoutError(
                f"Groq did not answer within {self.timeout_seconds:.0f}s", provider=PROVIDER
            ) from e
        except httpx.HTTPError as e:
            raise LLMServerError(f"Groq network error: {e}", provider=PROVIDER) from e

        if resp.status_code == 400 and _error_code(resp) == "json_validate_failed":
            # In JSON mode Groq rejects output that isn't valid JSON, and returns
            # the model's text in the error. We pass that text back as a normal response so
            # the caller's validate-and-retry logic handles it like any bad JSON.
            failed = _error_body(resp).get("failed_generation", "")
            return LLMResponse(
                text=failed,
                provider=PROVIDER,
                model=self.model,
                latency_ms=watch.elapsed_ms,
                stop_reason="json_validate_failed",
            )
        if resp.status_code != 200:
            raise translate_error(resp)
        return parse_response(resp.json(), self.model, watch.elapsed_ms)

    async def aclose(self) -> None:
        await self._http.aclose()


def to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Our messages -> OpenAI-format message dicts."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
        elif m.role == "assistant" and m.tool_calls:
            out.append(
                {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in m.tool_calls
                    ],
                }
            )
        else:
            out.append({"role": m.role, "content": m.content})
    return out


def to_openai_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def parse_response(data: dict[str, Any], model: str, latency_ms: float) -> LLMResponse:
    """OpenAI-format JSON -> LLMResponse."""
    choice = data["choices"][0]
    message = choice.get("message") or {}
    calls = []
    for c in message.get("tool_calls") or []:
        raw = c["function"].get("arguments") or "{}"
        try:
            args = json.loads(raw)
        except json.JSONDecodeError:
            # Keep the broken text so the agent can show the model its own mistake.
            args = {"_invalid_json_arguments": raw}
        calls.append(ToolCall(id=c["id"], name=c["function"]["name"], arguments=args))
    usage = data.get("usage") or {}
    return LLMResponse(
        text=message.get("content") or "",
        tool_calls=calls,
        input_tokens=usage.get("prompt_tokens", 0),
        output_tokens=usage.get("completion_tokens", 0),
        latency_ms=latency_ms,
        provider=PROVIDER,
        model=model,
        stop_reason=choice.get("finish_reason"),
    )


def translate_error(resp: httpx.Response) -> LLMError:
    code = resp.status_code
    detail = _error_body(resp).get("message") or resp.text[:300]
    if code == 429:
        retry_after = resp.headers.get("retry-after")
        return LLMRateLimitError(
            f"Groq rate limit (429): {detail}",
            provider=PROVIDER,
            status_code=code,
            retry_after=float(retry_after) if retry_after else None,
        )
    if code >= 500:
        return LLMServerError(
            f"Groq server error ({code}): {detail}", provider=PROVIDER, status_code=code
        )
    hint = " Check GROQ_API_KEY in .env." if code == 401 else ""
    if code == 404:
        hint = " Check LLM_MODEL: the model name may be wrong or retired."
    return LLMRequestError(
        f"Groq rejected the request ({code}): {detail}{hint}", provider=PROVIDER, status_code=code
    )


def _error_body(resp: httpx.Response) -> dict[str, Any]:
    try:
        return resp.json().get("error") or {}
    except (json.JSONDecodeError, AttributeError):
        return {}


def _error_code(resp: httpx.Response) -> str | None:
    return _error_body(resp).get("code")
