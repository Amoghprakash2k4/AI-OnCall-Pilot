import asyncio

import httpx
from pydantic import BaseModel, Field

from agent.config import Settings
from agent.llm.base import ToolCall
from agent.tools import Tool, ToolContext, ToolError, ToolRegistry
from agent.tools.registry import MAX_OUTPUT_CHARS


class EchoInput(BaseModel):
    text: str = Field(description="what to echo")
    times: int = Field(default=1, ge=1, le=3)


async def echo(ctx: ToolContext, args: EchoInput) -> str:
    """Repeat text. The model reads this docstring."""
    return args.text * args.times


async def broken(ctx: ToolContext, args: EchoInput) -> str:
    """Always fails like a backend would."""
    raise ToolError("Prometheus error: parse error at char 5")


async def crashing(ctx: ToolContext, args: EchoInput) -> str:
    """Has a bug."""
    return {}["missing"]


async def slow(ctx: ToolContext, args: EchoInput) -> str:
    """Never finishes in time."""
    await asyncio.sleep(10)
    return "late"


def registry(timeout: float = 1.0) -> ToolRegistry:
    ctx = ToolContext(Settings(_env_file=None), httpx.AsyncClient())
    tools = [
        Tool("echo", EchoInput, echo),
        Tool("broken", EchoInput, broken),
        Tool("crashing", EchoInput, crashing),
        Tool("slow", EchoInput, slow),
    ]
    return ToolRegistry(tools, ctx, timeout_seconds=timeout)


def call(name: str, **arguments) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=arguments)


def test_specs_come_from_docstring_and_input_model() -> None:
    spec = registry().specs()[0]
    assert spec.name == "echo"
    assert spec.description == "Repeat text. The model reads this docstring."
    assert spec.parameters["required"] == ["text"]
    assert spec.parameters["properties"]["times"]["maximum"] == 3
    assert "title" not in spec.parameters


async def test_valid_call() -> None:
    result = await registry().call(call("echo", text="ab", times=2))
    assert (result.ok, result.content) == (True, "abab")


async def test_failures_become_readable_results_not_exceptions() -> None:
    r = registry(timeout=0.05)
    cases = {
        "unknown": call("nope", text="x"),
        "bad args": call("echo", text="x", times=9),
        "tool error": call("broken", text="x"),
        "bug": call("crashing", text="x"),
        "timeout": call("slow", text="x"),
    }
    results = {k: await r.call(c) for k, c in cases.items()}
    assert all(not res.ok and res.content.startswith("Error:") for res in results.values())
    assert "Available: echo" in results["unknown"].content
    assert "times" in results["bad args"].content
    assert "parse error at char 5" in results["tool error"].content
    assert "KeyError" in results["bug"].content
    assert "longer than" in results["timeout"].content


async def test_output_is_truncated() -> None:
    result = await registry().call(call("echo", text="x" * 2000, times=3))
    assert len(result.content) == MAX_OUTPUT_CHARS


async def test_call_all_runs_in_parallel_and_keeps_order() -> None:
    r = registry(timeout=0.3)
    started = asyncio.get_running_loop().time()
    results = await r.call_all(
        [call("slow", text="a"), call("slow", text="b"), call("echo", text="c")]
    )
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 0.6  # two 0.3s timeouts ran side by side, not one after the other
    assert [res.call.arguments["text"] for res in results] == ["a", "b", "c"]
