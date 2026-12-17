"""Use tools that live in MCP servers, through the same interface as ToolRegistry.

    async with McpToolRegistry(stdio_servers(settings)) as registry:
        run = await investigate(alert, llm, registry)

On entry it starts (or connects to) each server, asks it for its tools (tools/list),
and remembers which server owns which tool. specs() and call_all() then work exactly
like the local ToolRegistry, so the agent loop doesn't know or care where tools run.
Like the local registry, call() never raises: transport problems become "Error: ..." text.
"""

import asyncio
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Self

from mcp import Client, StdioServerParameters

from agent.config import Settings
from agent.llm.base import ToolCall, ToolSpec
from agent.tools.base import truncate
from agent.tools.registry import MAX_OUTPUT_CHARS, TOOL_TIMEOUT_SECONDS, ToolResult

# server name -> python module that runs it over stdio
SERVER_MODULES = {
    "observability": "mcp_servers.observability",
    "deploys": "mcp_servers.deploys",
    "remediation": "mcp_servers.remediation",  # write actions: never given to the LLM
}
READ_ONLY_SERVERS = ("observability", "deploys")


def stdio_servers(
    settings: Settings, names: tuple[str, ...] = READ_ONLY_SERVERS
) -> dict[str, StdioServerParameters]:
    """How to launch each server as a subprocess. The settings the tools need are passed
    as environment variables, so e.g. the eval's per-scenario deploy log is respected."""
    env = {
        "PROMETHEUS_URL": str(settings.prometheus_url),
        "LOKI_URL": str(settings.loki_url),
        "JAEGER_URL": str(settings.jaeger_url),
        "DEPLOY_HISTORY_PATH": str(settings.deploy_history_path),
        "HTTP_TIMEOUT_SECONDS": str(settings.http_timeout_seconds),
        "INCIDENT_DB_PATH": str(settings.incident_db_path),
        "REMEDIATION_POLICY_PATH": str(settings.remediation_policy_path),
    }
    return {
        name: StdioServerParameters(
            command=sys.executable, args=["-m", SERVER_MODULES[name]], env=env, cwd=Path.cwd()
        )
        for name in names
    }


class McpToolRegistry:
    """Tools from one or more MCP servers. `servers` maps a name to anything mcp.Client
    accepts: StdioServerParameters (subprocess), a URL (HTTP), or a Server (in-process,
    for tests)."""

    def __init__(self, servers: dict[str, Any], timeout_seconds: float = TOOL_TIMEOUT_SECONDS):
        self.servers = servers
        self.timeout_seconds = timeout_seconds
        self._stack = AsyncExitStack()
        self._owner: dict[str, Client] = {}  # tool name -> client connected to its server
        self._specs: list[ToolSpec] = []

    async def __aenter__(self) -> Self:
        try:
            for name, target in self.servers.items():
                client = await self._stack.enter_async_context(Client(target))
                for tool in (await client.list_tools()).tools:
                    if tool.name in self._owner:
                        raise RuntimeError(f"tool {tool.name!r} offered twice (again by {name})")
                    self._owner[tool.name] = client
                    self._specs.append(
                        ToolSpec(
                            name=tool.name,
                            description=tool.description or "",
                            parameters=dict(tool.input_schema),
                        )
                    )
        except BaseException:
            await self._stack.aclose()  # don't leave server processes running
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    def specs(self) -> list[ToolSpec]:
        return list(self._specs)

    async def call(self, call: ToolCall) -> ToolResult:
        start = time.perf_counter()
        ok, content = await self._run(call)
        latency = round((time.perf_counter() - start) * 1000, 1)
        return ToolResult(call, truncate(content, MAX_OUTPUT_CHARS), ok, latency)

    async def call_all(self, calls: list[ToolCall]) -> list[ToolResult]:
        return list(await asyncio.gather(*(self.call(c) for c in calls)))

    async def _run(self, call: ToolCall) -> tuple[bool, str]:
        client = self._owner.get(call.name)
        if client is None:
            return False, f"Error: unknown tool '{call.name}'. Available: {', '.join(self._owner)}."
        try:
            async with asyncio.timeout(self.timeout_seconds):
                result = await client.call_tool(call.name, call.arguments)
        except TimeoutError:
            return False, f"Error: {call.name} took longer than {self.timeout_seconds:.0f}s."
        except Exception as e:  # noqa: BLE001  server crashed, pipe closed, protocol error...
            return False, f"Error: MCP call {call.name} failed: {type(e).__name__}: {e}"
        text = "\n".join(c.text for c in result.content if c.type == "text")
        return not result.is_error, text or "(empty result)"
