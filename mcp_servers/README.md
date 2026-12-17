# mcp_servers/

Read-only MCP servers exposing the agent's investigation tools (Milestone 5):

| Server | Module | Tools |
|---|---|---|
| oncall-observability | `mcp_servers.observability` | get_service_health, get_slow_traces, search_logs, query_metrics |
| oncall-deploys | `mcp_servers.deploys` | get_recent_deploys |

Both wrap the same `ToolRegistry` the agent uses locally (`common.py`), so tool
descriptions, schemas, validation and errors are identical in `--tools=local` and
`--tools=mcp`. All tools carry `readOnlyHint: true`. Write actions (M6) will live in a
separate `remediation/` server behind human approval.

## Use them from the agent

```bash
make investigate A=HighLatency S=gateway-service ARGS=--tools=mcp
uv run python -m eval.run --name <name> --tools mcp
```

## Use them from any MCP client (Claude Desktop, Claude Code, an IDE)

Run `make up` first. Then add this to the client's MCP config (Claude Desktop:
`claude_desktop_config.json`; Claude Code: `.mcp.json` in a project), with your path:

```json
{
  "mcpServers": {
    "oncall-observability": {
      "command": "uv",
      "args": ["--directory", "/ABSOLUTE/PATH/TO/AI_On_Call_Pilot", "run", "python", "-m", "mcp_servers.observability"],
      "env": {"UV_PYTHON": "3.12"}
    },
    "oncall-deploys": {
      "command": "uv",
      "args": ["--directory", "/ABSOLUTE/PATH/TO/AI_On_Call_Pilot", "run", "python", "-m", "mcp_servers.deploys"],
      "env": {"UV_PYTHON": "3.12"}
    }
  }
}
```

Then ask the client e.g. "Is anything wrong with order-service?" and it can call the same
tools the agent uses.
