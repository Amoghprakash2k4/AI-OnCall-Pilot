"""Turn a list of the agent's Tools into a read-only MCP server.

MCP (Model Context Protocol) is a standard way for an AI application (the "client",
here our agent) to discover and call tools that live in another process (the "server").
The wire format is JSON-RPC 2.0, usually over the server's stdin/stdout ("stdio") or HTTP:

    client -> server   tools/list               which tools do you have?
    server -> client   [{name, description, inputSchema, annotations}, ...]
    client -> server   tools/call {name, arguments}
    server -> client   {content: [{type: "text", text: ...}], isError: false}

The server wraps the SAME ToolRegistry the agent uses locally: same descriptions,
same JSON Schemas, same validation and error messages. Only the transport changes, so
`--tools=local` and `--tools=mcp` are directly comparable.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import anyio
import httpx
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from agent.config import get_settings
from agent.llm.base import ToolCall
from agent.tools import ToolContext, ToolRegistry
from agent.tools.base import Tool

VERSION = "0.5.0"

# Every tool here only reads. The annotations let any MCP client (Claude Desktop, an
# IDE, our agent) know that calling them is safe without asking a human first.
READ_ONLY = types.ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

RegistryFactory = Callable[[], AbstractAsyncContextManager[ToolRegistry]]


def default_registry(tools: list[Tool]) -> RegistryFactory:
    """Real backends: settings from the environment/.env, one shared HTTP client."""

    @asynccontextmanager
    async def make() -> AsyncIterator[ToolRegistry]:
        settings = get_settings()
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
            yield ToolRegistry(tools, ToolContext(settings, http))

    return make


# Tools that change the system: clients should ask a human before calling them. They are
# idempotent only because every call carries an idempotency key (see remediation/).
DESTRUCTIVE = types.ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)


def build_server(
    name: str,
    instructions: str,
    tools: list[Tool],
    make_registry: RegistryFactory | None = None,
    annotations: types.ToolAnnotations = READ_ONLY,
) -> Server:
    """An MCP server exposing `tools`. Tests pass `make_registry` with fake backends."""
    factory = make_registry or default_registry(tools)

    @asynccontextmanager
    async def lifespan(_server: Server) -> AsyncIterator[ToolRegistry]:
        # Runs once per connection: the registry (and its HTTP client) lives as long as
        # the client stays connected, instead of being rebuilt for every call.
        async with factory() as registry:
            yield registry

    async def list_tools(ctx, _params) -> types.ListToolsResult:
        registry: ToolRegistry = ctx.lifespan_context
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=spec.name,
                    description=spec.description,
                    input_schema=spec.parameters,
                    annotations=annotations,
                )
                for spec in registry.specs()
            ]
        )

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        registry: ToolRegistry = ctx.lifespan_context
        # registry.call never raises: errors come back as text with ok=False, which MCP
        # reports as isError=true (a tool-level error the model can read, not a crash).
        result = await registry.call(
            ToolCall(id="mcp", name=params.name, arguments=dict(params.arguments or {}))
        )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=result.content)],
            is_error=not result.ok,
        )

    return Server(
        name,
        version=VERSION,
        instructions=instructions,
        lifespan=lifespan,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def serve_stdio(server: Server) -> None:
    """Run the server over stdin/stdout until the client disconnects. Nothing else may
    write to stdout: it is the protocol channel (logs go to stderr)."""

    async def main() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)
