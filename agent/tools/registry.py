"""Tool registry: describes tools to the LLM and runs the calls it asks for.

Tool use ("function calling"), step by step:
1. We send the model a list of ToolSpecs: name + description + JSON Schema of the args.
2. Instead of answering, the model may reply with tool calls: {name, arguments}.
   The model does NOT run anything. It only asks.
3. Our code (this file) validates the arguments, runs the function and returns text.
4. That text goes back to the model as a `tool` message, and the model continues.

`call()` never raises: any failure (unknown tool, bad arguments, backend down,
timeout) becomes an error result the model can read and react to, e.g. by fixing
its PromQL. A crash would end the whole investigation over one bad query.
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from agent.llm.base import ToolCall, ToolSpec
from agent.tools.base import Tool, ToolContext, ToolError, truncate

TOOL_TIMEOUT_SECONDS = 30.0
# ~1,000 tokens. Big tool outputs hurt three ways: every later step re-sends them
# (cost and rate limits grow with each step), they push the model toward its context
# limit, and models attend worse to facts buried in long text.
MAX_OUTPUT_CHARS = 4000


@dataclass
class ToolResult:
    call: ToolCall
    content: str
    ok: bool
    latency_ms: float


class ToolSource(Protocol):
    """What the agent loop needs from a set of tools. Implemented by ToolRegistry (tools
    run in this process) and McpToolRegistry (tools run in MCP servers)."""

    def specs(self) -> list[ToolSpec]: ...

    async def call_all(self, calls: list[ToolCall]) -> list[ToolResult]: ...


def schema_for(tool: Tool) -> dict[str, Any]:
    """JSON Schema of the tool's input model, minus Pydantic's noise ("title" keys)."""

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: clean(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(tool.input_model.model_json_schema())


class ToolRegistry:
    def __init__(
        self, tools: list[Tool], ctx: ToolContext, timeout_seconds: float = TOOL_TIMEOUT_SECONDS
    ) -> None:
        self.tools = {t.name: t for t in tools}
        self.ctx = ctx
        self.timeout_seconds = timeout_seconds

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(name=t.name, description=t.description, parameters=schema_for(t))
            for t in self.tools.values()
        ]

    async def call(self, call: ToolCall) -> ToolResult:
        start = time.perf_counter()
        ok, content = await self._run(call)
        latency = round((time.perf_counter() - start) * 1000, 1)
        return ToolResult(call, truncate(content, MAX_OUTPUT_CHARS), ok, latency)

    async def call_all(self, calls: list[ToolCall]) -> list[ToolResult]:
        """Run several calls in parallel; results come back in the same order."""
        return list(await asyncio.gather(*(self.call(c) for c in calls)))

    async def _run(self, call: ToolCall) -> tuple[bool, str]:
        tool = self.tools.get(call.name)
        if tool is None:
            return False, f"Error: unknown tool '{call.name}'. Available: {', '.join(self.tools)}."
        try:
            args = tool.input_model.model_validate(call.arguments)
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(map(str, err['loc'])) or '(args)'}: {err['msg']}" for err in e.errors()
            )
            return False, f"Error: invalid arguments for {call.name}: {problems}"
        try:
            async with asyncio.timeout(self.timeout_seconds):
                return True, await tool.func(self.ctx, args)
        except ToolError as e:
            return False, f"Error: {e}"
        except TimeoutError:
            return False, f"Error: {call.name} took longer than {self.timeout_seconds:.0f}s."
        except httpx.HTTPError as e:
            return False, f"Error: network problem in {call.name}: {e}"
        except Exception as e:  # noqa: BLE001  a bug in a tool must not kill the run
            return False, f"Error: {call.name} failed unexpectedly: {type(e).__name__}: {e}"
