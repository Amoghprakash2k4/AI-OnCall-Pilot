"""Pick where tools run: in this process ("local") or in MCP servers ("mcp")."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import httpx

from agent.config import Settings
from agent.tools import ALL_TOOLS, ToolContext, ToolRegistry
from agent.tools.mcp_client import McpToolRegistry, stdio_servers
from agent.tools.registry import ToolSource

ToolMode = Literal["local", "mcp"]
TOOL_MODES: tuple[ToolMode, ...] = ("local", "mcp")


@asynccontextmanager
async def open_tools(
    mode: ToolMode, settings: Settings, http: httpx.AsyncClient
) -> AsyncIterator[ToolSource]:
    """local: call the tool functions directly. mcp: start the MCP servers as
    subprocesses and call the same tools over the protocol; they stop on exit."""
    if mode == "local":
        yield ToolRegistry(ALL_TOOLS, ToolContext(settings, http))
    else:
        async with McpToolRegistry(stdio_servers(settings)) as registry:
            yield registry
