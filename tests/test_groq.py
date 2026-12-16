"""GroqClient against a fake HTTP server (httpx.MockTransport): no network, no key."""

import json

import httpx
import pytest

from agent.llm.base import Message, ToolCall, ToolSpec
from agent.llm.errors import LLMRateLimitError, LLMRequestError, LLMServerError
from agent.llm.groq import GroqClient
from agent.models import Diagnosis


def client_with(handler) -> GroqClient:
    return GroqClient("test-key", "llama-test", transport=httpx.MockTransport(handler))


def ok(content: str | None = "hi", tool_calls: list | None = None) -> httpx.Response:
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        },
    )


async def test_request_shape_and_response_parsing() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return ok('{"a": 1}')

    resp = await client_with(handler).generate(
        "sys prompt", [Message.user("hello")], response_schema=Diagnosis, temperature=0.1
    )
    body = seen["body"]
    assert seen["auth"] == "Bearer test-key"
    assert body["messages"][0] == {"role": "system", "content": "sys prompt"}
    assert body["messages"][1] == {"role": "user", "content": "hello"}
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0.1
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ('{"a": 1}', 12, 3)


async def test_tool_calls_round_trip() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return ok(
            None,
            [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "get_logs", "arguments": '{"service": "x"}'},
                }
            ],
        )

    tool = ToolSpec(name="get_logs", description="d", parameters={"type": "object"})
    call = ToolCall(id="c0", name="get_logs", arguments={"service": "y"})
    history = [
        Message.user("q"),
        Message.assistant("", [call]),
        Message.tool_result(call, "3 lines"),
    ]
    resp = await client_with(handler).generate("s", history, tools=[tool])

    assert resp.tool_calls == [ToolCall(id="c1", name="get_logs", arguments={"service": "x"})]
    msgs = seen["body"]["messages"]
    assert msgs[2]["tool_calls"][0]["function"]["arguments"] == '{"service": "y"}'
    assert msgs[3] == {"role": "tool", "tool_call_id": "c0", "content": "3 lines"}
    assert seen["body"]["tools"][0]["function"]["name"] == "get_logs"
    assert "response_format" not in seen["body"]


@pytest.mark.parametrize(
    ("status", "headers", "error"),
    [
        (429, {"retry-after": "7"}, LLMRateLimitError),
        (503, {}, LLMServerError),
        (401, {}, LLMRequestError),
    ],
)
async def test_errors_are_translated(status: int, headers: dict, error: type) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, json={"error": {"message": "nope"}})

    with pytest.raises(error) as info:
        await client_with(handler).generate("s", [Message.user("q")])
    if status == 429:
        assert info.value.retry_after == 7
    if status == 401:
        assert "GROQ_API_KEY" in str(info.value)


async def test_json_validate_failed_becomes_normal_reply() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "json_validate_failed",
                    "message": "bad",
                    "failed_generation": "{oops",
                }
            },
        )

    resp = await client_with(handler).generate("s", [Message.user("q")], response_schema=Diagnosis)
    assert resp.text == "{oops"  # handed to diagnose_v1's repair retry


async def test_timeout_is_translated() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    from agent.llm.errors import LLMTimeoutError

    with pytest.raises(LLMTimeoutError):
        await client_with(handler).generate("s", [Message.user("q")])
