"""Remediation guard (allow-list, approval, idempotency, rate limit) and its MCP server."""

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from mcp import Client

from agent.config import Settings
from agent.store import Store
from agent.tools import ToolContext, ToolRegistry
from mcp_servers import remediation
from mcp_servers.remediation import actions
from mcp_servers.remediation.guard import ActionPolicy, Denied, Policy, Remediator, load_policy

POLICY = Policy(
    actions={"restart_service": ActionPolicy(services=["payment-service"])},
    max_actions_per_service_per_hour=2,
    approval_ttl_minutes=15,
)


class FakeExecutor:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail

    async def __call__(self, action: str, service: str) -> str:
        self.calls.append((action, service))
        if self.fail:
            raise RuntimeError("docker said no")
        return f"did {action}({service})"


def approved(store: Store, action: str = "restart_service", service: str = "payment-service"):
    inc = store.create_incident({"name": "X", "service": service, "started_at": "2026-12-17"})
    a = store.request_approval(inc.id, action, service, "because", 15)
    store.decide(a.id, True, by="amogh")
    return a


async def test_runs_once_with_approval_and_replays_by_key(tmp_path: Path) -> None:
    store, ex = Store(tmp_path / "db"), FakeExecutor()
    r, a = Remediator(store, POLICY, ex), approved(Store(tmp_path / "db"))
    assert await r.run("restart_service", "payment-service", a.id, "key-0001") == (
        "did restart_service(payment-service)"
    )
    replay = await r.run("restart_service", "payment-service", a.id, "key-0001")
    assert "Already executed" in replay and ex.calls == [("restart_service", "payment-service")]


async def test_refuses_without_approval_or_outside_allow_list(tmp_path: Path) -> None:
    store, ex = Store(tmp_path / "db"), FakeExecutor()
    r = Remediator(store, POLICY, ex)
    pending = store.request_approval(
        store.create_incident({"name": "X"}).id, "restart_service", "payment-service", "r", 15
    )
    with pytest.raises(Denied, match="pending, not approved"):
        await r.run("restart_service", "payment-service", pending.id, "key-0001")
    with pytest.raises(Denied, match="no approval APR-made-up"):
        await r.run("restart_service", "payment-service", "APR-made-up", "key-0002")
    a = approved(store, service="order-service")
    with pytest.raises(Denied, match="not in the allow-list"):  # approved, but not allowed
        await r.run("restart_service", "order-service", a.id, "key-0003")
    assert ex.calls == []
    assert [e["event"] for e in store.audit_log() if e["event"] == "denied"] == ["denied"] * 3


async def test_rate_limit(tmp_path: Path) -> None:
    store, ex = Store(tmp_path / "db"), FakeExecutor()
    r = Remediator(store, POLICY, ex)
    for i in range(2):
        await r.run("restart_service", "payment-service", approved(store).id, f"key-000{i}")
    with pytest.raises(Denied, match="rate limit"):
        await r.run("restart_service", "payment-service", approved(store).id, "key-0009")


async def test_failure_is_recorded(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    r = Remediator(store, POLICY, FakeExecutor(fail=True))
    with pytest.raises(RuntimeError, match="docker said no"):
        await r.run("restart_service", "payment-service", approved(store).id, "key-0001")
    assert store.audit_log()[-1]["event"] == "execution_failed"


def test_rollback_plan() -> None:
    h = [
        {
            "timestamp": "t1",
            "service": "order-service",
            "version": "1.0.1",
            "previous_version": "1.0.0",
            "config": {"DB_POOL_SIZE": "10"},
        },
        {
            "timestamp": "t2",
            "service": "payment-service",
            "version": "2.0.0",
            "previous_version": "1.0.0",
            "config": {},
        },
        {
            "timestamp": "t3",
            "service": "order-service",
            "version": "1.1.0",
            "previous_version": "1.0.1",
            "config": {"DB_POOL_SIZE": "1"},
        },
    ]
    assert actions.rollback_plan(h, "order-service")[:2] == ("1.0.1", {"DB_POOL_SIZE": "10"})
    assert actions.rollback_plan(h, "payment-service")[:2] == ("1.0.0", {})
    with pytest.raises(actions.ActionError, match="nothing to roll back"):
        actions.rollback_plan(h, "gateway-service")


def test_shipped_policy_loads() -> None:
    policy = load_policy(Path("mcp_servers/remediation/policy.yaml"))
    assert policy.allows("rollback_deploy", "order-service")
    assert not policy.allows("drop_database", "order-service")


def server_for(settings: Settings):
    @asynccontextmanager
    async def make():
        yield ToolRegistry(remediation.TOOLS, ToolContext(settings, httpx.AsyncClient()))

    return remediation.create_server(make)


async def test_mcp_server_marks_tools_destructive_and_enforces_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_restart(service: str) -> str:
        return f"Restarted {service}"

    monkeypatch.setattr(actions, "restart_service", fake_restart)
    settings = Settings(_env_file=None, incident_db_path=tmp_path / "db")
    async with Client(server_for(settings)) as client:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {"restart_service", "rollback_deploy"}
        assert all(t.annotations.destructive_hint for t in tools)
        denied = await client.call_tool(
            "restart_service",
            {
                "service": "payment-service",
                "approval_id": "APR-none",
                "idempotency_key": "k-12345678",
            },
        )
        assert denied.is_error and "Refused" in denied.content[0].text
        a = approved(Store(tmp_path / "db"))
        ok = await client.call_tool(
            "restart_service",
            {"service": "payment-service", "approval_id": a.id, "idempotency_key": "k-12345678"},
        )
        assert not ok.is_error and ok.content[0].text == "Restarted payment-service"
