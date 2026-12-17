"""MCP server: read-only access to metrics (Prometheus), logs (Loki) and traces (Jaeger).

uv run python -m mcp_servers.observability      # speaks MCP over stdin/stdout
"""

from agent.tools import ALL_TOOLS
from mcp_servers.common import build_server

TOOL_NAMES = ("get_service_health", "get_slow_traces", "search_logs", "query_metrics")
TOOLS = [t for t in ALL_TOOLS if t.name in TOOL_NAMES]

INSTRUCTIONS = (
    "Read-only observability for the demo system (gateway-service -> order-service -> "
    "payment-service, plus Postgres). Start with get_service_health, then follow the "
    "evidence with get_slow_traces, search_logs and query_metrics. Nothing here changes "
    "the system."
)


def create_server(make_registry=None):
    return build_server("oncall-observability", INSTRUCTIONS, TOOLS, make_registry)
