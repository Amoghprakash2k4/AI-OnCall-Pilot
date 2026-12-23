"""The public demo (demo/): limits, the event hub, recordings, the web API, and one whole
live run with fakes (LLM, Prometheus, the fault endpoint, the remediation executor)."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from agent.config import Settings
from agent.llm.base import LLMResponse, ToolCall
from agent.llm.fake import FakeLLMClient
from agent.tools import ToolContext, ToolRegistry
from demo import recordings
from demo.hub import Hub
from demo.limits import Usage, code_matches, visitor_key
from demo.live import LiveDemo
from demo.server import create_app
from demo.settings import DEFAULT_SCENARIOS, DemoSettings
from faults.scenario import Scenario
from mcp_servers import remediation
from mcp_servers.remediation import actions

# ------------------------------------------------------------------ limits


def usage(tmp_path: Path, **kw) -> Usage:
    args = {"daily_runs": 3, "runs_per_visitor": 2, "cooldown_seconds": 0} | kw
    return Usage(tmp_path / "usage.json", **args)


def test_code_matches() -> None:
    assert code_matches("s3cret", "s3cret")
    assert not code_matches("s3cre", "s3cret")
    assert not code_matches(None, "s3cret")


def test_per_visitor_and_daily_caps(tmp_path: Path) -> None:
    u = usage(tmp_path)
    a, b = visitor_key("1.1.1.1"), visitor_key("2.2.2.2")
    u.record(a)
    u.record(a)
    assert "your 2 live runs" in u.refusal(a)
    assert u.refusal(b) is None
    u.record(b)
    assert u.runs_left() == 0
    assert "used up" in u.refusal(b)


def test_counters_reset_on_a_new_day(tmp_path: Path) -> None:
    day = [datetime(2026, 12, 23, tzinfo=UTC)]
    u = usage(tmp_path, now=lambda: day[0])
    for _ in range(3):
        u.record("v")
    assert u.runs_left() == 0
    day[0] = datetime(2026, 12, 24, tzinfo=UTC)
    assert u.runs_left() == 3 and u.refusal("v") is None


def test_cooldown_after_a_run(tmp_path: Path) -> None:
    u = usage(tmp_path, cooldown_seconds=60)
    u.finished()
    assert "try again in" in u.refusal("v")


def test_visitor_key_does_not_store_the_ip() -> None:
    assert "1.2.3.4" not in visitor_key("1.2.3.4")


# ------------------------------------------------------------------ hub


async def test_late_subscriber_gets_the_backlog_then_live_events() -> None:
    hub = Hub()
    hub.new_run()
    hub.publish("run", scenario={"id": "x"})
    stream = hub.subscribe()
    assert (await anext(stream))["type"] == "run"  # missed earlier, delivered first
    hub.publish("phase", phase="injecting")
    assert (await anext(stream))["phase"] == "injecting"
    await stream.aclose()
    assert hub.viewers == 0


# ------------------------------------------------------------------ recordings


@pytest.mark.parametrize("scenario_id", DEFAULT_SCENARIOS)
def test_committed_recordings_tell_the_story_in_order(scenario_id: str) -> None:
    rec = recordings.load(Path("demo/recordings"), scenario_id)
    assert rec is not None, "run: uv run python -m demo.recordings export"
    events = rec["events"]
    types = [e["type"] for e in events]
    assert types[0] == "run" and events[-1] == {**events[-1], "type": "phase", "phase": "done"}
    assert [e["t"] for e in events] == sorted(e["t"] for e in events)
    order = [t for t in types if t in ("alert", "step", "diagnosis", "decision", "closed")]
    assert order.index("alert") < order.index("step") < order.index("diagnosis")
    assert order.index("diagnosis") < order.index("closed")
    if "decision" in order:
        assert order.index("diagnosis") < order.index("decision")


# ------------------------------------------------------------------ the web API + a run

CODE = "letmein-123"
ALERT = {"name": "HighErrorRate", "service": "gateway-service"}


def scenario() -> Scenario:
    return Scenario.model_validate(
        {
            "id": "payment_down",
            "title": "payment-service is down",
            "description": "stopped",
            "inject": [{"kind": "http", "method": "PUT", "url": "http://fault/inject"}],
            "undo": [{"kind": "http", "method": "PUT", "url": "http://fault/undo"}],
            "alert": {**ALERT, "synthetic": True, "description": "99% 5xx"},
            "expected": {
                "services": ["payment-service"],
                "categories": ["downstream_failure"],
                "root_cause": "payment-service is down",
                "fix": "start it",
                "actions": ["restart_service(payment-service)"],
            },
        }
    )


def fake_llm() -> FakeLLMClient:
    diagnosis = {
        "root_cause": "payment-service is down",
        "root_cause_service": "payment-service",
        "category": "downstream_failure",
        "confidence": 0.9,
        "evidence": ["get_service_health: payment-service DOWN"],
        "suggested_fix": "restart payment-service",
        "fix_risk": "low",
        "proposed_action": {
            "action": "restart_service",
            "service": "payment-service",
            "reason": "it is down",
        },
    }

    def step(name: str, args: dict) -> LLMResponse:
        return LLMResponse(tool_calls=[ToolCall(id="c", name=name, arguments=args)])

    return FakeLLMClient(
        [step("get_recent_deploys", {}), step("submit_diagnosis", diagnosis), "# RCA\nok"]
    )


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.host}{request.url.path}")
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": []}})
        if request.url.path == "/api/v1/query":
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        return httpx.Response(200, json={})

    async def fake_restart(service: str) -> str:
        calls.append(f"restart {service}")
        return f"Restarted {service}."

    monkeypatch.setattr(actions, "restart_service", fake_restart)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    demo = DemoSettings(
        _env_file=None,
        access_code=CODE,
        state_dir=tmp_path / "state",
        scenarios=["payment_down"],
        settle_seconds=0.01,
        cooldown_seconds=0,
    )
    settings = Settings(_env_file=None, verify_timeout_seconds=2)
    live = LiveDemo(demo, settings, fake_llm(), http, Hub())
    live.scenarios = {"payment_down": scenario()}

    @asynccontextmanager
    async def make():
        yield ToolRegistry(remediation.TOOLS, ToolContext(live.settings, http))

    live.runner_options = {
        "remediation_servers": {"remediation": remediation.create_server(make)},
        "verify_poll_seconds": 0.01,
    }
    live.quiet_settle_seconds = 0
    return demo, settings, live, http, calls


@asynccontextmanager
async def client(setup):
    demo, settings, live, http, _ = setup
    async with TestClient(TestServer(create_app(demo, settings, live, http))) as c:
        yield c


async def test_info_lists_scenarios_without_leaking_the_code(setup) -> None:
    async with client(setup) as c:
        resp = await c.get("/api/info")
        body = await resp.json()
        assert resp.status == 200
        assert [s["id"] for s in body["scenarios"]] == ["payment_down"]
        assert body["live_enabled"] and body["runs_left_today"] == 15
        assert CODE not in json.dumps(body)


async def test_live_run_needs_the_access_code(setup) -> None:
    async with client(setup) as c:
        for body in ({"scenario": "payment_down"}, {"scenario": "payment_down", "code": "x"}):
            resp = await c.post("/api/runs", json=body)
            assert resp.status == 403
        resp = await c.post("/api/runs", json={"scenario": "nope", "code": CODE})
        assert resp.status == 400


async def test_only_the_starter_can_approve(setup) -> None:
    async with client(setup) as c:
        resp = await c.post("/api/decision", json={"token": "forged", "approve": True})
        assert resp.status == 403


async def test_a_whole_live_run_with_a_visitor_approval(setup) -> None:
    demo, settings, live, http, calls = setup
    async with client(setup) as c:
        resp = await c.post("/api/runs", json={"scenario": "payment_down", "code": CODE})
        assert resp.status == 200
        token = (await resp.json())["token"]
        second = await c.post("/api/runs", json={"scenario": "payment_down", "code": CODE})
        assert second.status == 409  # one run at a time

        for _ in range(200):  # wait until the agent has asked for approval
            if any(e["type"] == "diagnosis" for e in live.hub.events):
                break
            await asyncio.sleep(0.02)
        resp = await c.post("/api/decision", json={"token": token, "approve": True})
        assert resp.status == 200, await resp.text()
        again = await c.post("/api/decision", json={"token": token, "approve": True})
        assert again.status == 409  # an approval is decided once

        await asyncio.wait_for(live.task, timeout=10)

    types = [e["type"] for e in live.hub.events]
    phases = [e["phase"] for e in live.hub.events if e["type"] == "phase"]
    assert types[0] == "run" and "step" in types and "diagnosis" in types
    last_step = max(i for i, t in enumerate(types) if t == "step")
    assert last_step < types.index("diagnosis")  # the submit step is shown first
    assert phases == [
        "injecting",
        "investigating",
        "awaiting_approval",
        "remediating",
        "verifying",
        "resetting",
        "done",
    ]
    closed = next(e for e in live.hub.events if e["type"] == "closed")
    assert closed["state"] == "resolved"
    decision = next(e for e in live.hub.events if e["type"] == "decision")
    assert decision == {**decision, "status": "approved", "by": "web-visitor"}
    audit = [e["event"] for e in live.hub.events if e["type"] == "audit"]
    assert "approval_approved" in audit and "execution_succeeded" in audit
    assert "PUT fault/inject" in calls and "restart payment-service" in calls
    assert calls.index("restart payment-service") < calls.index("PUT fault/undo")
    assert not live.marker.exists()  # the run finished and cleaned up


# ------------------------------------------------------------------ static site (GitHub Pages)


def test_recordings_never_show_the_decision_before_the_diagnosis() -> None:
    """The page pauses at the diagnosis for the visitor to approve; nothing after it may
    reveal the recorded decision early."""
    for path in Path("demo/recordings").glob("*.json"):
        events = json.loads(path.read_text())["events"]
        types = [e["type"] for e in events]
        diagnosis = types.index("diagnosis")
        for e in events[:diagnosis]:
            assert e["type"] != "decision", path
            assert e.get("event") not in ("approval_approved", "approval_rejected"), path


def test_published_site_is_complete_and_up_to_date() -> None:
    """docs/play/ is what GitHub Pages serves. It must hold every scenario, be in static
    mode, and use the current page code (run `make site` after changing demo/static/)."""
    site = Path("docs/play")
    assert 'data-mode="static"' in (site / "index.html").read_text()
    for name in ("app.js", "style.css"):
        assert (site / "static" / name).read_text() == (Path("demo/static") / name).read_text()
    index = json.loads((site / "recordings" / "index.json").read_text())
    ids = [s["id"] for s in index["scenarios"]]
    assert len(ids) == 10 and not index["live_enabled"]
    for sid in ids:
        assert json.loads((site / "recordings" / f"{sid}.json").read_text())["events"]
    assert Path("docs/.nojekyll").exists()


@pytest.mark.skipif(
    not (recordings.DEFAULT_SOURCE / "state").exists(),
    reason="the fix eval's state files are git-ignored (only on the machine that ran it)",
)
def test_static_site_export(tmp_path: Path) -> None:
    from demo.site import export

    out = tmp_path / "docs" / "play"
    ids = export(out, recordings.DEFAULT_SOURCE)
    assert len(ids) == 10  # every scenario, including the ones the agent got wrong
    assert 'data-mode="static"' in (out / "index.html").read_text()
    assert (tmp_path / "docs" / ".nojekyll").exists()


async def test_a_run_cut_short_is_undone_at_the_next_start(setup) -> None:
    """The server stopped mid-run (marker left behind) before any alert fired: the next
    start must undo the fault anyway."""
    demo, settings, live, http, calls = setup
    live.marker.parent.mkdir(parents=True, exist_ok=True)
    live.marker.write_text("payment_down")
    await live.recover()
    await asyncio.wait_for(live.task, timeout=10)
    assert "PUT fault/undo" in calls
    assert not live.marker.exists()


async def test_a_clean_start_does_nothing(setup) -> None:
    demo, settings, live, http, calls = setup
    await live.recover()  # no marker, no alerts: nothing to do
    assert live.task is None and "PUT fault/undo" not in calls
