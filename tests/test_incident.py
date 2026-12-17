"""The incident workflow end to end with fakes: LLM, Prometheus, remediation executor."""

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from agent.config import Settings
from agent.incident import IncidentRunner, poll_once
from agent.llm.base import LLMResponse, ToolCall
from agent.llm.fake import FakeLLMClient
from agent.store import State, Store
from agent.tools import ToolContext, ToolRegistry
from mcp_servers import remediation
from mcp_servers.remediation import actions

ALERT = {
    "name": "HighErrorRate",
    "service": "gateway-service",
    "severity": "critical",
    "started_at": "2026-12-17T10:00:00Z",
    "description": "99% 5xx",
}


def diagnosis(action: dict | None) -> dict:
    return {
        "root_cause": "payment-service is down",
        "root_cause_service": "payment-service",
        "category": "downstream_failure",
        "confidence": 0.9,
        "evidence": ["get_recent_deploys: none"],
        "suggested_fix": "restart payment-service",
        "fix_risk": "low",
        "proposed_action": action,
    }


RESTART = {"action": "restart_service", "service": "payment-service", "reason": "it is down"}


def step(*calls: tuple[str, dict]) -> LLMResponse:
    return LLMResponse(
        tool_calls=[ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(calls)],
        input_tokens=10,
    )


def llm_for(action: dict | None) -> FakeLLMClient:
    return FakeLLMClient(
        [
            step(("get_recent_deploys", {})),
            step(("submit_diagnosis", diagnosis(action))),
            "# RCA: payment-service down\n## Summary\n...",  # the RCA draft
        ]
    )


def prometheus(alerts: list[dict]):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "success", "data": {"alerts": alerts}})

    return handler


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    executed: list[str] = []

    async def fake_restart(service: str) -> str:
        executed.append(service)
        return f"Restarted {service}."

    monkeypatch.setattr(actions, "restart_service", fake_restart)
    settings = Settings(
        _env_file=None,
        incident_db_path=tmp_path / "db",
        incident_dir=tmp_path / "incidents",
        agent_runs_dir=tmp_path / "runs",
        deploy_history_path=tmp_path / "none.jsonl",
        verify_timeout_seconds=2,
    )
    return settings, Store(settings.incident_db_path), executed


class Recorder:
    """A Notifier that records what it was told."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def opened(self, incident) -> None:
        self.events.append("opened")

    async def progress(self, incident, step) -> None:
        self.events.append("progress")

    async def diagnosed(self, incident, diagnosis, approval) -> None:
        self.events.append(f"diagnosed:{approval.action if approval else None}")

    async def decided(self, incident, approval) -> None:
        self.events.append(f"decided:{approval.status}")

    async def remediated(self, incident, ok, output) -> None:
        self.events.append(f"remediated:{ok}")

    async def closed(self, incident, rca) -> None:
        self.events.append(f"closed:{incident.state.value}")


def runner(settings, store, llm, alerts=(), auto_approve="eval-bot") -> IncidentRunner:
    http = httpx.AsyncClient(transport=httpx.MockTransport(prometheus(list(alerts))))

    @asynccontextmanager
    async def make():
        yield ToolRegistry(remediation.TOOLS, ToolContext(settings, http))

    return IncidentRunner(
        store,
        settings,
        llm,
        http,
        Recorder(),
        auto_approve_by=auto_approve,
        remediation_servers={"remediation": remediation.create_server(make)},
        settle_seconds=0,
        verify_poll_seconds=0.01,
    )


async def test_approved_restart_resolves_the_incident(env) -> None:
    settings, store, executed = env
    r = runner(settings, store, llm_for(RESTART))
    inc = await r.handle(store.create_incident(ALERT).id)
    assert inc.state is State.RESOLVED and executed == ["payment-service"], inc.outcome
    assert Path(inc.rca_path).read_text().startswith("# RCA")
    assert [e for e in r.notifier.events if e != "progress"] == [
        "diagnosed:restart_service",
        "decided:approved",
        "remediated:True",
        "closed:resolved",
    ]
    trail = [e["event"] for e in store.audit_log(inc.id)]
    for expected in (
        "approval_requested",
        "approval_approved",
        "execution_started",
        "execution_succeeded",
        "rca_drafted",
    ):
        assert expected in trail
    assert (
        next(e for e in store.audit_log(inc.id) if e["event"] == "approval_approved")["actor"]
        == "eval-bot"
    )


async def test_no_safe_action_escalates_without_touching_anything(env) -> None:
    settings, store, executed = env
    inc = await runner(settings, store, llm_for(None)).handle(store.create_incident(ALERT).id)
    assert inc.state is State.ESCALATED and "needs a human" in inc.outcome
    assert executed == [] and inc.rca_path


async def test_rejection_escalates(env) -> None:
    settings, store, executed = env
    r = runner(settings, store, llm_for(RESTART), auto_approve=None)
    incident = store.create_incident(ALERT)

    async def reject_when_asked(incident, diagnosis, approval) -> None:
        store.decide(approval.id, False, by="amogh")

    r.notifier.diagnosed = reject_when_asked
    inc = await r.handle(incident.id)
    assert inc.state is State.ESCALATED and "rejected by amogh" in inc.outcome
    assert executed == []


async def test_alert_still_firing_means_failed(env) -> None:
    settings, store, executed = env
    still = [
        {
            "labels": {"alertname": "HighErrorRate", "service": "gateway-service"},
            "state": "firing",
            "activeAt": "2026-12-17T10:00:00Z",
            "annotations": {},
        }
    ]
    inc = await runner(settings, store, llm_for(RESTART), alerts=still).handle(
        store.create_incident(ALERT).id
    )
    assert inc.state is State.FAILED and "did not clear" in inc.outcome
    assert executed == ["payment-service"]


class Crash(Exception):
    """Simulates the process dying (not an LLMError, so nothing catches it)."""


async def test_crash_mid_investigation_resumes_from_checkpoint(env) -> None:
    settings, store, executed = env
    incident = store.create_incident(ALERT)
    crashing = FakeLLMClient([step(("get_recent_deploys", {})), Crash("power cut")])
    with pytest.raises(Crash):
        await runner(settings, store, crashing).handle(incident.id)
    saved = store.incident(incident.id)
    assert saved.state is State.INVESTIGATING and len(saved.run["steps"]) == 1

    fresh = FakeLLMClient([step(("submit_diagnosis", diagnosis(RESTART))), "# RCA\n"])
    inc = await runner(settings, store, fresh).handle(incident.id)  # e.g. after a restart
    assert inc.state is State.RESOLVED
    assert [s["step"] for s in inc.run["steps"]] == [1, 2]  # step 1 was not repeated
    first_call_after_resume = fresh.calls[0].messages
    assert any(
        m.role == "tool" and m.name == "get_recent_deploys" for m in first_call_after_resume
    )  # the model saw step 1's result


async def test_poll_groups_related_alerts_and_skips_seen_ones(env) -> None:
    settings, store, _ = env
    alerts = [
        {
            "labels": {"alertname": "HighErrorRate", "service": s, "severity": "critical"},
            "state": "firing",
            "activeAt": "2026-12-17T10:00:00Z",
            "annotations": {"description": "x"},
        }
        for s in ("gateway-service", "order-service")
    ]
    r = runner(settings, store, llm_for(None), alerts=alerts)
    tasks: dict = {}
    await poll_once(r, tasks)
    await poll_once(r, tasks)  # same alerts again: nothing new
    for t in tasks.values():
        await t
    (incident,) = store.recent_incidents()
    assert incident.alert["service"] == "gateway-service"
    assert [a["service"] for a in incident.related] == ["order-service"]
