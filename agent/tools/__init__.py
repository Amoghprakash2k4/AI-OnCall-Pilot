"""The agent's read-only investigation tools."""

from agent.tools.base import SERVICES, Tool, ToolContext, ToolError
from agent.tools.deploys import RecentDeploysInput, get_recent_deploys
from agent.tools.logs import SearchLogsInput, search_logs
from agent.tools.metrics import (
    QueryMetricsInput,
    ServiceHealthInput,
    get_service_health,
    query_metrics,
)
from agent.tools.registry import ToolRegistry, ToolResult
from agent.tools.traces import SlowTracesInput, get_slow_traces

ALL_TOOLS: list[Tool] = [
    Tool("get_service_health", ServiceHealthInput, get_service_health),
    Tool("get_recent_deploys", RecentDeploysInput, get_recent_deploys),
    Tool("get_slow_traces", SlowTracesInput, get_slow_traces),
    Tool("search_logs", SearchLogsInput, search_logs),
    Tool("query_metrics", QueryMetricsInput, query_metrics),
]

__all__ = [
    "ALL_TOOLS",
    "SERVICES",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
]
