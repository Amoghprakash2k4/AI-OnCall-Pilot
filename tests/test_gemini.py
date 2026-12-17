"""Gemini conversion and error mapping, tested without calling the API."""

from google.genai import errors as genai_errors
from google.genai import types

from agent.llm.base import Message, ToolCall
from agent.llm.errors import LLMRateLimitError, LLMRequestError, LLMServerError
from agent.llm.gemini import parse_response, to_contents, translate_error


def test_to_contents_maps_roles_and_merges_tool_results() -> None:
    calls = [ToolCall(id="a", name="t1", arguments={"x": 1}), ToolCall(id="b", name="t2")]
    contents = to_contents(
        [
            Message.user("q"),
            Message.assistant("thinking", calls),
            Message.tool_result(calls[0], "r1"),
            Message.tool_result(calls[1], "r2"),
        ]
    )
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[1].parts[1].function_call.name == "t1"
    results = contents[2].parts
    assert [p.function_response.name for p in results] == ["t1", "t2"]
    assert results[0].function_response.response == {"result": "r1"}


def test_parse_response_drops_thoughts_and_counts_thinking_tokens() -> None:
    response = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(text="hidden reasoning", thought=True),
                        types.Part(text='{"ok": true}'),
                        types.Part(
                            function_call=types.FunctionCall(name="get_logs", args={"n": 5})
                        ),
                    ],
                ),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=100, candidates_token_count=20, thoughts_token_count=30
        ),
    )
    r = parse_response(response, "gemini-x", 12.0)
    assert r.text == '{"ok": true}'
    assert r.tool_calls[0].name == "get_logs" and r.tool_calls[0].arguments == {"n": 5}
    assert r.tool_calls[0].id  # generated when Gemini omits it
    assert (r.input_tokens, r.output_tokens, r.stop_reason) == (100, 50, "STOP")


def test_translate_error() -> None:
    def err(code: int, msg: str = "x", details: list | None = None) -> genai_errors.APIError:
        body = {"error": {"code": code, "message": msg, "status": "S", "details": details or []}}
        return genai_errors.APIError(code, body)

    rate = translate_error(err(429, details=[{"@type": "RetryInfo", "retryDelay": "17s"}]))
    assert isinstance(rate, LLMRateLimitError) and rate.retry_after == 17
    assert isinstance(translate_error(err(503)), LLMServerError)
    bad_model = translate_error(err(404, "model not found"))
    assert isinstance(bad_model, LLMRequestError) and "LLM_MODEL" in str(bad_model)


def test_thought_signature_round_trip() -> None:
    """Gemini 3 needs the signature it attached to a function call sent back with it."""
    response = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(name="get_logs", args={}),
                            thought_signature=b"\x00secret\xff",
                        )
                    ],
                )
            )
        ]
    )
    call = parse_response(response, "m", 1.0).tool_calls[0]
    assert call.provider_metadata  # stored as base64 text, JSON-safe

    contents = to_contents(
        [
            Message.user("q"),
            Message.assistant("", [call]),
            Message.tool_result(call, "r"),
            Message.user("last step"),
        ]
    )
    assert contents[1].parts[0].thought_signature == b"\x00secret\xff"
    # the follow-up user text joins the tool-result turn (Gemini wants one user turn)
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[2].parts[1].text == "last step"
