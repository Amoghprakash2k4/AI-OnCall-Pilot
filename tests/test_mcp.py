"""MCP servers and the MCP client registry: same tools, same results as local mode.

Most tests connect to the servers in-process (mcp.Client(server)): the full protocol,
no subprocess. One test launches a real server over stdio.
"""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from mcp import Client

from agent.agent import investigate
from agent.config import Settings
from agent.llm.base import LLMResponse, ToolCall
from agent.llm.fake import FakeLLMClient
from agent.models import Alert
from agent.tools import ALL_TOOLS, ToolContext, ToolRegistry
from agent.tools.mcp_client import McpToolRegistry, stdio_servers
from mcp_servers import deploys, observability

NOW = datetime.now(UTC)


def health_backend(request: httpx.Request) -> httpx.Response:
    """Fake Prometheus: every service is up with a few numbers."""
    q = request.url.params.get("query", "")
    if q.startswith("up"):
        result = [{"metric": {}, "value": [0, "1"]}]
    elif "hikaricp" in q:
        result = [{"metric": {"__name__": "hikaricp_connections_active"}, "value": [0, "3"]}]
    else:
        result = [{"metric": {}, "value": [0, "0.25"]}]
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


def write_history(path: Path) -> Path:
    row = {
        "timestamp": (NOW - timedelta(minutes=8)).isoformat(),
        "service": "payment-service",
        "version": "1.1.0",
        "previous_version": "1.0.0",
        "changed_config": {"PAYMENT_DELAY_MS": "3000"},
    }
    path.write_text(json.dumps(row) + "\n")
    return path


def fake_settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, deploy_history_path=write_history(tmp_path / "h.jsonl"))


def local_registry(settings: Settings) -> ToolRegistry:
    http = httpx.AsyncClient(transport=httpx.MockTransport(health_backend))
    return ToolRegistry(ALL_TOOLS, ToolContext(settings, http))


def fake_servers(settings: Settings) -> dict:
    """Both MCP servers, in-process, backed by the same fakes as local_registry."""

    def factory(tools):
        @asynccontextmanager
        async def make():
            http = httpx.AsyncClient(transport=httpx.MockTransport(health_backend))
            yield ToolRegistry(tools, ToolContext(settings, http))

        return make

    return {
        "observability": observability.create_server(factory(observability.TOOLS)),
        "deploys": deploys.create_server(factory(deploys.TOOLS)),
    }


async def test_mcp_specs_match_local_specs(tmp_path: Path) -> None:
    settings = fake_settings(tmp_path)
    local = {s.name: s for s in local_registry(settings).specs()}
    async with McpToolRegistry(fake_servers(settings)) as remote:
        mcp_specs = {s.name: s for s in remote.specs()}
    assert mcp_specs.keys() == local.keys()  # all 5 tools, split over 2 servers
    for name, spec in local.items():
        assert mcp_specs[name].description == spec.description
        assert mcp_specs[name].parameters == spec.parameters


async def test_tools_are_marked_read_only(tmp_path: Path) -> None:
    server = fake_servers(fake_settings(tmp_path))["observability"]
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    assert tools and all(t.annotations.read_only_hint for t in tools)
    assert all(t.annotations.destructive_hint is False for t in tools)


async def test_mcp_results_match_local_results(tmp_path: Path) -> None:
    settings = fake_settings(tmp_path)
    calls = [
        ToolCall(id="1", name="get_service_health", arguments={"service": "order-service"}),
        ToolCall(id="2", name="get_recent_deploys", arguments={"minutes_back": 60}),
        ToolCall(id="3", name="search_logs", arguments={"service": "nope"}),  # invalid
        ToolCall(id="4", name="restart_service", arguments={}),  # doesn't exist
    ]
    local = await local_registry(settings).call_all(calls)
    async with McpToolRegistry(fake_servers(settings)) as remote:
        over_mcp = await remote.call_all(calls)
    for a, b in zip(local[:3], over_mcp[:3], strict=True):
        assert (a.ok, a.content) == (b.ok, b.content)
    assert over_mcp[0].ok and "order-service: UP" in over_mcp[0].content
    assert "PAYMENT_DELAY_MS=3000" in over_mcp[1].content
    assert not over_mcp[2].ok and "invalid arguments" in over_mcp[2].content
    assert not over_mcp[3].ok and "unknown tool 'restart_service'" in over_mcp[3].content


async def test_agent_investigates_through_mcp(tmp_path: Path, alert: Alert) -> None:
    submit = {
        "root_cause": "payment slow after deploy",
        "root_cause_service": "payment-service",
        "category": "bad_deploy",
        "confidence": 0.8,
        "evidence": ["get_recent_deploys: payment-service 1.1.0 8m ago"],
        "suggested_fix": "roll back payment-service",
        "fix_risk": "low",
    }
    llm = FakeLLMClient(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(id="a", name="get_recent_deploys", arguments={}),
                    ToolCall(
                        id="b", name="get_service_health", arguments={"service": "payment-service"}
                    ),
                ],
            ),
            LLMResponse(
                text="", tool_calls=[ToolCall(id="c", name="submit_diagnosis", arguments=submit)]
            ),
        ]
    )
    async with McpToolRegistry(fake_servers(fake_settings(tmp_path))) as registry:
        run = await investigate(alert, llm, registry, runs_dir=None)
    assert run.stop_reason == "diagnosis"
    assert [c.ok for c in run.steps[0].tool_calls] == [True, True], run.steps[0].tool_calls
    offered = {t.name for t in llm.calls[0].tools}
    assert {"get_recent_deploys", "query_metrics", "submit_diagnosis"} <= offered


async def test_real_stdio_subprocess(tmp_path: Path) -> None:
    """The real transport: launch `python -m mcp_servers.deploys`, talk JSON-RPC over
    its stdin/stdout. Needs no network (the deploy tool reads a file)."""
    settings = fake_settings(tmp_path)
    servers = {"deploys": stdio_servers(settings)["deploys"]}
    async with McpToolRegistry(servers) as registry:
        assert [s.name for s in registry.specs()] == ["get_recent_deploys"]
        (result,) = await registry.call_all(
            [ToolCall(id="1", name="get_recent_deploys", arguments={"minutes_back": 60})]
        )
    assert result.ok and "payment-service 1.0.0 -> 1.1.0" in result.content
