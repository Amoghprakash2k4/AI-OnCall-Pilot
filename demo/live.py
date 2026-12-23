"""One live run of the demo: break the real system, then let the real workflow handle it.

    inject fault -> wait for its alert -> IncidentRunner (investigate -> propose ->
    the visitor approves or rejects -> remediate -> verify -> RCA) -> undo the fault

This is eval/fix.py's run_one with two changes: a person approves (the web page's
button, instead of auto-approval), and every step is published to the Hub so browsers
can follow along. The runner, tools, store and remediation server are the same code the
CLI and Slack use.

Only one run at a time: there is one demo stack, and two faults at once would confuse
the agent and the visitor.
"""

import asyncio
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from agent.agent import StepRecord
from agent.config import Settings
from agent.incident import IncidentRunner
from agent.llm.base import LLMClient
from agent.models import Diagnosis
from agent.store import Approval, Incident, Store
from demo.hub import Hub
from demo.settings import DemoSettings
from eval.run import current_alert
from faults.actions import FaultError, active_alerts, run_actions, wait_for_alert, wait_for_quiet
from faults.scenario import Scenario, load_scenarios

log = logging.getLogger("demo")

RESULT_CHARS = 2500  # tool results shown in the browser are cut to this length
APPROVER = "web-visitor"  # recorded in the audit log as the human who decided


def step_event(step: StepRecord) -> dict[str, Any]:
    """A StepRecord as the browser shows it: the model's note and each tool call."""
    return {
        "step": step.step,
        "thought": step.thought,
        "note": step.note,
        "tool_calls": [
            {
                "name": c.name,
                "arguments": c.arguments,
                "ok": c.ok,
                "result": c.result[:RESULT_CHARS],
                "latency_ms": round(c.latency_ms),
            }
            for c in step.tool_calls
        ],
    }


def approval_event(approval: Approval | None) -> dict[str, Any] | None:
    if approval is None:
        return None
    return {
        "id": approval.id,
        "action": approval.action,
        "service": approval.service,
        "reason": approval.reason,
        "expires_at": approval.expires_at.isoformat(),
    }


@dataclass
class WebNotifier:
    """The incident workflow's Notifier (see agent/incident.py), publishing to the Hub."""

    hub: Hub

    async def opened(self, incident: Incident) -> None:
        self.hub.publish("phase", phase="investigating", incident_id=incident.id)

    async def progress(self, incident: Incident, step: StepRecord) -> None:
        self.hub.publish("step", **step_event(step))

    async def diagnosed(
        self, incident: Incident, diagnosis: Diagnosis, approval: Approval | None
    ) -> None:
        # The runner publishes steps from background tasks (agent/incident.py on_step):
        # yield once so the last step reaches the browser before the diagnosis does.
        await asyncio.sleep(0)
        self.hub.publish(
            "diagnosis",
            diagnosis=diagnosis.model_dump(mode="json"),
            approval=approval_event(approval),
        )
        if approval is not None:
            self.hub.publish("phase", phase="awaiting_approval")

    async def decided(self, incident: Incident, approval: Approval) -> None:
        self.hub.publish("decision", status=approval.status, by=approval.decided_by)
        if approval.status == "approved":
            self.hub.publish("phase", phase="remediating")

    async def remediated(self, incident: Incident, ok: bool, output: str) -> None:
        self.hub.publish("remediation", ok=ok, output=output)
        if ok:
            self.hub.publish("phase", phase="verifying")

    async def closed(self, incident: Incident, rca: str) -> None:
        self.hub.publish("closed", state=incident.state.value, outcome=incident.outcome, rca=rca)


class Busy(Exception):
    """A run is already in progress."""


class LiveDemo:
    def __init__(
        self,
        demo: DemoSettings,
        settings: Settings,
        llm: LLMClient,
        http: httpx.AsyncClient,
        hub: Hub,
    ) -> None:
        self.demo = demo
        self.hub = hub
        self.llm = llm
        self.http = http
        state = demo.state_dir
        self.history = state / "deploys.jsonl"  # fresh per run: see _run
        # Exists from the moment a fault is injected until it has been undone. Left behind
        # = the server stopped mid-run, so the fault may still be in place: see recover().
        self.marker = state / "run-in-progress"
        # The agent, the rollback tool and the remediation server (a subprocess: these
        # paths reach it as environment variables) all use the demo's own files.
        self.settings = settings.model_copy(
            update={
                "deploy_history_path": self.history,
                "incident_db_path": state / "oncall.db",
                "incident_dir": state / "incidents",
                "agent_runs_dir": state / "runs",
                "remediation_policy_path": demo.policy_path,
            }
        )
        self.store = Store(self.settings.incident_db_path)
        self.scenarios = {s.id: s for s in load_scenarios(ids=demo.scenarios)}
        self.task: asyncio.Task | None = None
        self.scenario: Scenario | None = None
        self.started_at: datetime | None = None
        self.token: str | None = None  # proves "I started this run" when approving
        self.approval_id: str | None = None
        self._incident_id: str | None = None
        self._audit_seen = 0
        # Tests replace these: an in-process remediation server, faster polling.
        self.runner_options: dict[str, Any] = {}
        self.quiet_settle_seconds = 10.0

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def system_quiet(self) -> bool:
        """No alert pending or firing: the stack has recovered from the last run."""
        try:
            return not await active_alerts(self.http, str(self.settings.prometheus_url))
        except httpx.HTTPError:
            return False

    async def recover(self) -> None:
        """At server start, undo a fault a previous run may have left in place: when the
        run-in-progress marker is still there (stopped mid-run, even before any alert
        fired), or when an alert is firing. Visitors then start from a clean system.
        After a reboot Prometheus may still be starting: wait for it (up to 2 minutes)."""
        if self.marker.exists():
            log.warning("a run was cut short (%s): undoing every scenario", self.marker.read_text())
            self.task = asyncio.create_task(self._reset_all())
            return
        for _ in range(24):
            try:
                alerts = await active_alerts(self.http, str(self.settings.prometheus_url))
                break
            except httpx.HTTPError:
                await asyncio.sleep(5)
        else:
            log.error("Prometheus unreachable at startup; live runs will wait for it")
            return
        if not any(a["state"] == "firing" for a in alerts):  # pending = startup noise
            return
        log.warning("alerts active at startup: resetting every scenario")
        self.task = asyncio.create_task(self._reset_all())

    async def _reset_all(self) -> None:
        self.hub.new_run()
        self.hub.publish("phase", phase="resetting")
        await self._undo_everything()
        self.marker.unlink(missing_ok=True)
        self.hub.publish("phase", phase="done")

    def start(self, scenario_id: str) -> str:
        """Start a run in the background. Returns the token that may approve its action."""
        if self.busy:
            raise Busy("A live run is already in progress. You can watch it.")
        scenario = self.scenarios[scenario_id]  # KeyError: the server checks first
        self.scenario, self.started_at = scenario, datetime.now(UTC)
        self.token, self.approval_id = secrets.token_urlsafe(24), None
        self._incident_id, self._audit_seen = None, 0
        self.hub.new_run()
        self.task = asyncio.create_task(self._run(scenario))
        return self.token

    def decide(self, token: str | None, approve: bool) -> Approval:
        """The visitor's Approve/Reject click. Only the visitor who started the run may
        decide; the store refuses a second decision or an expired approval (ValueError)."""
        if not (token and self.token and secrets.compare_digest(token, self.token)):
            raise PermissionError("Only the visitor who started this run can approve it.")
        if self.approval_id is None and self._incident_id:  # the audit poll may lag 1 s
            self.approval_id = self.store.incident(self._incident_id).approval_id
        if self.approval_id is None:
            raise ValueError("Nothing is waiting for approval.")
        return self.store.decide(self.approval_id, approve, by=APPROVER)

    # -- the run ------------------------------------------------------------------------

    async def _run(self, s: Scenario) -> None:
        hub = self.hub
        hub.publish("run", scenario=scenario_info(s))
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        self.marker.write_text(s.id)  # before injecting: a crash from here on is recoverable
        self.history.parent.mkdir(parents=True, exist_ok=True)
        self.history.unlink(missing_ok=True)  # old demos' deploys would mislead the agent
        audit_task: asyncio.Task | None = None
        try:
            hub.publish("phase", phase="injecting")
            await run_actions(s.inject, self.http, self.history)
            t0 = datetime.now(UTC)
            if not s.alert.synthetic:
                hub.publish(
                    "phase", phase="waiting_alert", alert=s.alert.name, service=s.alert.service
                )
                await wait_for_alert(
                    self.http,
                    str(self.settings.prometheus_url),
                    s.alert.name,
                    s.alert.service,
                    s.alert.timeout_seconds,
                )
            alert = await current_alert(self.http, self.settings, s, t0)
            hub.publish("alert", alert=alert.model_dump(mode="json"))
            incident = self.store.create_incident(alert.model_dump(mode="json"))
            runner = IncidentRunner(
                self.store,
                self.settings,
                self.llm,
                self.http,
                WebNotifier(hub),
                settle_seconds=self.demo.settle_seconds,
                **self.runner_options,
            )
            self._incident_id = incident.id
            audit_task = asyncio.create_task(self._follow())
            await runner.notifier.opened(incident)
            await runner.handle(incident.id)
        except FaultError as e:
            hub.publish("error", message=f"The fault did not produce its alert: {e}")
        except Exception as e:  # keep the demo up whatever happens; the reset still runs
            log.exception("live run failed")
            hub.publish("error", message=f"The run stopped: {type(e).__name__}: {e}")
        finally:
            if audit_task:
                audit_task.cancel()
                self._publish_new_audit()
            self.token = None
            hub.publish("phase", phase="resetting")
            await self._reset(s)
            self.marker.unlink(missing_ok=True)
            hub.publish("phase", phase="done")

    async def _follow(self) -> None:
        """Publish the incident's audit trail as it grows, and notice the approval id."""
        while True:
            self._publish_new_audit()
            await asyncio.sleep(1)

    def _publish_new_audit(self) -> None:
        if self._incident_id is None:
            return
        rows = self.store.audit_log(self._incident_id)
        for row in rows[self._audit_seen :]:
            details = {k: v for k, v in row["details"].items() if k != "alert"}
            if row["event"] == "approval_requested":
                self.approval_id = details.get("approval_id")
            self.hub.publish(
                "audit", ts=row["ts"], actor=row["actor"], event=row["event"], details=details
            )
        self._audit_seen = len(rows)

    async def _reset(self, s: Scenario) -> None:
        """Undo the fault (a no-op if the fix already did) and wait for a quiet system.
        If that fails, undo every offered scenario, which returns all services to their
        normal version and settings."""
        prometheus = str(self.settings.prometheus_url)
        settle = self.quiet_settle_seconds
        try:
            await run_actions(s.undo, self.http, self.history)
            await wait_for_quiet(self.http, prometheus, timeout=300, settle=settle)
            return
        except Exception as e:
            log.warning("reset after %s failed (%s); undoing every scenario", s.id, e)
        await self._undo_everything()

    async def _undo_everything(self) -> None:
        """Undo every offered scenario: all services back to their normal version and
        settings, and no lock left in Postgres. Then wait for the alerts to clear."""
        for other in self.scenarios.values():
            try:
                await run_actions(other.undo, self.http, self.history)
            except Exception as e:
                log.warning("undo of %s failed: %s", other.id, e)
        try:
            await wait_for_quiet(
                self.http,
                str(self.settings.prometheus_url),
                timeout=300,
                settle=self.quiet_settle_seconds,
            )
        except FaultError as e:
            log.error("system still not quiet after a full reset: %s", e)
            self.hub.publish("error", message="The system did not fully recover; it needs a look.")


def scenario_info(s: Scenario) -> dict[str, Any]:
    """What the page shows about a scenario. The expected answer is shown only after
    the run, so the visitor can check the agent against it."""
    return {
        "id": s.id,
        "title": s.title,
        "description": " ".join(s.description.split()),
        "alert": {"name": s.alert.name, "service": s.alert.service},
        "expected": {
            "services": s.expected.services,
            "root_cause": " ".join(s.expected.root_cause.split()),
            "fix": s.expected.fix,
            "actions": s.expected.actions,
        },
    }
