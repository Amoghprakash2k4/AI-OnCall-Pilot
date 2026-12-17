"""Gemini adapter, using Google's official `google-genai` SDK.

Its job is translation only: our Message/ToolSpec -> Gemini's Content/FunctionDeclaration,
Gemini's response -> our LLMResponse, and SDK exceptions -> our LLMError types.
Retries and logging are added around it by agent.llm.factory.

Gemini differences worth knowing:
- Roles are "user" and "model" (not "assistant"); tool results go back as a
  `function_response` part in a "user" turn.
- The system prompt is a config field (`system_instruction`), not a message.
- Structured output: `response_mime_type="application/json"` + `response_json_schema`
  makes the model generate JSON that follows the schema (constrained decoding).
- Gemini 2.5 models "think" before answering; those hidden tokens are billed as output
  (`thoughts_token_count`), so we add them to output_tokens.
"""

import asyncio
import base64
import re
from typing import Any

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from agent.llm.base import LLMClient, LLMResponse, Message, Stopwatch, ToolCall, ToolSpec
from agent.llm.errors import (
    LLMError,
    LLMRateLimitError,
    LLMRequestError,
    LLMServerError,
    LLMTimeoutError,
)

PROVIDER = "GEMINI"


class GeminiClient(LLMClient):
    """LLMClient for Google Gemini (AI Studio API key)."""

    provider = PROVIDER

    def __init__(self, api_key: str, model: str, timeout_seconds: float = 60.0) -> None:
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_seconds * 1000),  # the SDK wants milliseconds
                retry_options=types.HttpRetryOptions(attempts=1),  # we retry ourselves
            ),
        )

    async def generate(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
        )
        if tools:
            config.tools = [types.Tool(function_declarations=[to_declaration(t) for t in tools])]
        elif response_schema is not None:
            # Gemini cannot combine forced-JSON output with tools, so JSON mode is
            # only switched on for tool-less calls.
            config.response_mime_type = "application/json"
            config.response_json_schema = response_schema.model_json_schema()

        watch = Stopwatch()
        try:
            # Backstop timeout in case the SDK's own timeout does not fire.
            async with asyncio.timeout(self.timeout_seconds + 5):
                response = await self._client.aio.models.generate_content(
                    model=self.model, contents=to_contents(messages), config=config
                )
        except (TimeoutError, httpx.TimeoutException) as e:
            raise LLMTimeoutError(
                f"Gemini did not answer within {self.timeout_seconds:.0f}s", provider=PROVIDER
            ) from e
        except genai_errors.APIError as e:
            raise translate_error(e) from e
        except httpx.HTTPError as e:
            raise LLMServerError(f"Gemini network error: {e}", provider=PROVIDER) from e
        return parse_response(response, self.model, watch.elapsed_ms)


def to_declaration(tool: ToolSpec) -> types.FunctionDeclaration:
    """Our ToolSpec -> Gemini FunctionDeclaration (JSON Schema passed through as-is)."""
    return types.FunctionDeclaration(
        name=tool.name, description=tool.description, parameters_json_schema=tool.parameters
    )


def to_contents(messages: list[Message]) -> list[types.Content]:
    """Our messages -> Gemini contents. Consecutive tool results are merged into one
    turn, because Gemini expects all answers to one batch of calls together."""
    contents: list[types.Content] = []
    for m in messages:
        if m.role == "user":
            # A user message right after tool results joins that same "user" turn.
            previous = contents[-1] if contents else None
            if previous and previous.role == "user" and previous.parts:
                previous.parts.append(types.Part(text=m.content))
            else:
                contents.append(types.Content(role="user", parts=[types.Part(text=m.content)]))
        elif m.role == "assistant":
            parts: list[types.Part] = []
            if m.content:
                parts.append(types.Part(text=m.content))
            parts += [
                types.Part(
                    function_call=types.FunctionCall(name=c.name, args=c.arguments),
                    thought_signature=_decode_signature(c.provider_metadata),
                )
                for c in m.tool_calls
            ]
            contents.append(types.Content(role="model", parts=parts))
        else:  # tool result
            part = types.Part.from_function_response(
                name=m.name or "", response={"result": m.content}
            )
            previous = contents[-1] if contents else None
            if (
                previous
                and previous.role == "user"
                and previous.parts
                and all(p.function_response for p in previous.parts)
            ):
                previous.parts.append(part)
            else:
                contents.append(types.Content(role="user", parts=[part]))
    return contents


def parse_response(
    response: types.GenerateContentResponse, model: str, latency_ms: float
) -> LLMResponse:
    """Gemini response -> LLMResponse. Hidden "thought" parts are dropped from text."""
    candidate = response.candidates[0] if response.candidates else None
    text_parts: list[str] = []
    calls: list[ToolCall] = []
    if candidate and candidate.content and candidate.content.parts:
        for part in candidate.content.parts:
            if part.text and not part.thought:
                text_parts.append(part.text)
            if part.function_call:
                fc = part.function_call
                calls.append(
                    ToolCall(
                        # Gemini often omits call ids; make one so results can be matched.
                        id=fc.id or f"call_{len(calls)}_{fc.name}",
                        name=fc.name or "",
                        arguments=dict(fc.args or {}),
                        provider_metadata=_encode_signature(part.thought_signature),
                    )
                )
    usage = response.usage_metadata
    stop = candidate.finish_reason.name if candidate and candidate.finish_reason else None
    if candidate is None and response.prompt_feedback:
        stop = f"BLOCKED: {response.prompt_feedback.block_reason}"
    return LLMResponse(
        text="".join(text_parts),
        tool_calls=calls,
        input_tokens=(usage.prompt_token_count or 0) if usage else 0,
        output_tokens=((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0))
        if usage
        else 0,
        latency_ms=latency_ms,
        provider=PROVIDER,
        model=model,
        stop_reason=stop,
    )


def translate_error(error: genai_errors.APIError) -> LLMError:
    """SDK APIError -> our error type, with a message that says what to do."""
    code = error.code or 0
    detail = error.message or str(error)
    if code == 429:
        return LLMRateLimitError(
            f"Gemini rate limit (429): {detail}",
            provider=PROVIDER,
            status_code=code,
            retry_after=_retry_delay_seconds(error.details),
        )
    if code >= 500:
        return LLMServerError(
            f"Gemini server error ({code}): {detail}", provider=PROVIDER, status_code=code
        )
    hint = ""
    if code in (400, 401, 403) and "API key" in detail:
        hint = " Check GEMINI_API_KEY in .env."
    elif code == 404:
        hint = " Check LLM_MODEL: the model name may be wrong or retired."
    return LLMRequestError(
        f"Gemini rejected the request ({code}): {detail}{hint}", provider=PROVIDER, status_code=code
    )


def _retry_delay_seconds(details: Any) -> float | None:
    """Find Gemini's suggested wait: RetryInfo.retryDelay ("17s") in the error details,
    or "Please retry in 36.8s" in the message text."""
    text = str(details)
    match = re.search(r"retryDelay'?\"?:\s*'?\"?(\d+(?:\.\d+)?)s", text) or re.search(
        r"retry in (\d+(?:\.\d+)?)\s*s", text, re.IGNORECASE
    )
    return float(match.group(1)) if match else None


def _encode_signature(signature: bytes | None) -> dict[str, str]:
    """Gemini thought signatures are bytes; store them as base64 text (JSON-safe)."""
    if not signature:
        return {}
    return {"gemini_thought_signature": base64.b64encode(signature).decode("ascii")}


def _decode_signature(metadata: dict[str, str]) -> bytes | None:
    encoded = metadata.get("gemini_thought_signature")
    return base64.b64decode(encoded) if encoded else None
