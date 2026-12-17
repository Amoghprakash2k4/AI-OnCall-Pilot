"""MCP server: read-only deploy history (who deployed what version, with which config).

    uv run python -m mcp_servers.deploys            # speaks MCP over stdin/stdout

The history file comes from DEPLOY_HISTORY_PATH (default deploys/history.jsonl).
"""

from agent.tools import ALL_TOOLS
from mcp_servers.common import build_server

TOOLS = [t for t in ALL_TOOLS if t.name == "get_recent_deploys"]

INSTRUCTIONS = (
    "Read-only deploy history for the demo services: versions, times and config changes. "
    "Use it to answer 'what changed recently?'."
)


def create_server(make_registry=None):
    return build_server("oncall-deploys", INSTRUCTIONS, TOOLS, make_registry)
