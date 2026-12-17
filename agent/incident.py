"""The incident workflow: from a firing alert to a resolved (or escalated) incident.

    investigating ──► awaiting_approval ──► remediating ──► verifying ──► resolved
         │                    │                  │               │
         │ no safe action     │ rejected/expired │ action failed │ alert didn't clear
         ▼                    ▼                  ▼               ▼
     escalated            escalated            failed          failed
                         (every terminal state gets an RCA draft)

Each stage reads the incident from the store, does its work, and saves the next state
before moving on. That is what makes runs durable: if the process dies, `handle()` on
the same incident id continues from the saved state. The investigation itself resumes
from its last checkpointed step; the remediation call reuses the same idempotency key,
so a crash after the action ran can't run it twice.

The LLM never gets write tools. It only *proposes* an action (Diagnosis.proposed_action).
A human approves it (Slack button or CLI); then this code, not the model, calls the
remediation MCP server, which checks the approval again before acting.

    uv run python -m agent.incident run --alert HighErrorRate --service gateway-service
    uv run python -m agent.incident watch           # poll alerts, open incidents
    uv run python -m agent.incident approve APR-... / reject APR-...
    uv run python -m agent.incident list / show INC-...
"""

import argparse
import asyncio
import getpass
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import httpx

from agent.agent import RunRecord, StepRecord, investigate
from agent.config import Settings, get_settings
from agent.investigate import alert_from_prometheus
from agent.llm.base import LLMClient, ToolCall
from agent.llm.factory import create_llm_client
from agent.models import Alert, Diagnosis
from agent.rca import draft_rca
from agent.store import TERMINAL, Approval, Incident, State, Store
from agent.tools.mcp_client import McpToolRegistry, stdio_servers
from agent.tools.sources import ToolMode, open_tools
from mcp_servers.remediation.guard import load_policy

APPROVAL_POLL_SECONDS = 2.0


class Notifier(Protocol):
    """Where humans see the incident: the console, Slack, ..."""

    async def opened(self, incident: Incident) -> None: ...
    async def progress(self, incident: Incident, step: StepRecord) -> None: ...
    async def diagnosed(
        self, incident: Incident, diagnosis: Diagnosis, approval: Approval | None
    ) -> None: ...
    async def decided(self, incident: Incident, approval: Approval) -> None: ...
    async def remediated(self, incident: Incident, ok: bool, output: str) -> None: ...
    async def closed(self, incident: Incident, rca: str) -> None: ...


# ------------------------------------------------------------------ console notifier


@dataclass
class ConsoleNotifier:
    """Prints the incident to the terminal. interactive=True asks for the approval here."""

    store: Store
    interactive: bool = False

    async def opened(self, incident: Incident) -> None:
        a = incident.alert
        print(f"\n🔴 {incident.id}: {a['name']} on {a['service']}: {a.get('description', '')}")

    async def progress(self, incident: Incident, step: StepRecord) -> None:
        calls = ", ".join(c.name for c in step.tool_calls)
        print(f"   step {step.step}: {calls or step.note or '(thinking)'}")

    async def diagnosed(
        self, incident: Incident, diagnosis: Diagnosis, approval: Approval | None
    ) -> None:
        d = diagnosis
        print(f"🧭 Root cause ({d.category.value}, confidence {d.confidence:.2f}): {d.root_cause}")
        for e in d.evidence:
            print(f"     - {e}")
        if approval is None:
            print(f"🙋 No safe automatic action. Suggested: {d.suggested_fix}")
            return
        print(
            f"🛠  Proposed: {approval.action}({approval.service}): {approval.reason}\n"
            f"   Approve: make approve ID={approval.id}    Reject: make reject ID={approval.id}"
        )
        if self.interactive:
            answer = await asyncio.to_thread(input, "   Approve now? [y/N] ")
            approved, who = answer.strip().lower() == "y", f"console:{getpass.getuser()}"
            try:
                self.store.decide(approval.id, approved, by=who)
            except ValueError as e:  # decided elsewhere meanwhile, or expired
                print(f"   ({e})")

    async def decided(self, incident: Incident, approval: Approval) -> None:
        print(
            f"{'✅' if approval.status != 'rejected' else '❌'} {approval.id} "
            f"{approval.status} by {approval.decided_by}"
        )

    async def remediated(self, incident: Incident, ok: bool, output: str) -> None:
        print(f"{'🔧' if ok else '💥'} {output}")

    async def closed(self, incident: Incident, rca: str) -> None:
        icon = {State.RESOLVED: "🟢", State.ESCALATED: "🟠"}.get(incident.state, "🔴")
        print(
            f"{icon} {incident.id} {incident.state.value}: {incident.outcome}\n"
            f"   RCA draft: {incident.rca_path}"
        )


# ------------------------------------------------------------------ alerts


async def active_alert_keys(http: httpx.AsyncClient, prometheus_url: str) -> set[tuple[str, str]]:
    """(alertname, service) of every pending or firing alert."""
    resp = await http.get(prometheus_url.rstrip("/") + "/api/v1/alerts", timeout=10)
    resp.raise_for_status()
    return {
        (a["labels"].get("alertname", ""), a["labels"].get("service", ""))
        for a in resp.json()["data"]["alerts"]
    }


# ------------------------------------------------------------------ the runner


@dataclass
class IncidentRunner:
    store: Store
    settings: Settings
    llm: LLMClient
    http: httpx.AsyncClient
    notifier: Notifier
    tools: ToolMode = "local"
    auto_approve_by: str | None = None  # eval only: approve every proposal as this actor
    remediation_servers: dict | None = None  # default: the stdio remediation server
    settle_seconds: float = 60.0  # alerts must stay clear this long to count as resolved
    verify_poll_seconds: float = 5.0
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    async def handle(self, incident_id: str) -> Incident:
        """Drive one incident to a terminal state, starting from wherever it is."""
        lock = self._locks.setdefault(incident_id, asyncio.Lock())
        async with lock:  # one driver per incident, even if handle() is called twice
            incident = self.store.incident(incident_id)
            while incident.state not in TERMINAL:
                stage = {
                    State.INVESTIGATING: self._investigate,
                    State.AWAITING_APPROVAL: self._await_approval,
                    State.REMEDIATING: self._remediate,
                    State.VERIFYING: self._verify,
                }[incident.state]
                incident = await stage(incident)
            if incident.rca_path is None:
                incident = await self._write_rca(incident)
            return incident

    # -- stages: each returns the incident in its next state --------------------------

    async def _investigate(self, incident: Incident) -> Incident:
        alert = Alert.model_validate(incident.alert)
        resume = RunRecord.model_validate(incident.run) if incident.run else None

        def on_step(step: StepRecord) -> None:
            asyncio.get_running_loop().create_task(self.notifier.progress(incident, step))

        async with open_tools(self.tools, self.settings, self.http) as registry:
            run = await investigate(
                alert,
                self.llm,
                registry,
                max_steps=self.settings.agent_max_steps,
                max_tokens=self.settings.agent_max_tokens,
                runs_dir=self.settings.agent_runs_dir,
                on_step=on_step,
                checkpoint=lambda r: self.store.checkpoint(incident.id, r),
                resume=resume,
            )
        self.store.checkpoint(incident.id, run)
        d = run.diagnosis
        assert d is not None  # investigate() always returns one
        if run.stop_reason == "llm_error":
            return self._close(
                incident,
                State.ESCALATED,
                f"Investigation stopped (LLM error): {run.error}. Needs a human.",
            )
        policy = load_policy(self.settings.remediation_policy_path)
        p = d.proposed_action
        if p is None or not policy.allows(p.action, p.service):
            incident = self._close(
                incident,
                State.ESCALATED,
                f"No safe automatic action; needs a human. Suggested: {d.suggested_fix}",
            )
            await self.notifier.diagnosed(incident, d, None)
            return incident
        approval = self.store.request_approval(
            incident.id, p.action, p.service, p.reason, policy.approval_ttl_minutes
        )
        incident = self.store.update_incident(
            incident.id,
            state=State.AWAITING_APPROVAL,
            approval_id=approval.id,
            outcome=f"Waiting for approval of {p.action}({p.service})",
        )
        await self.notifier.diagnosed(incident, d, approval)
        if self.auto_approve_by:
            self.store.decide(approval.id, True, by=self.auto_approve_by)
        return incident

    async def _await_approval(self, incident: Incident) -> Incident:
        assert incident.approval_id
        while True:
            approval = self.store.approval(incident.approval_id)
            if approval.status != "pending":
                break
            if approval.expires_at < datetime.now(UTC):
                self.store.audit("agent", "approval_expired", incident.id, approval_id=approval.id)
                return self._close(
                    incident, State.ESCALATED, f"Approval {approval.id} expired; needs a human."
                )
            await asyncio.sleep(APPROVAL_POLL_SECONDS)
        await self.notifier.decided(incident, approval)
        if approval.status == "rejected":
            return self._close(
                incident,
                State.ESCALATED,
                f"{approval.action}({approval.service}) rejected by "
                f"{approval.decided_by}; needs a human.",
            )
        return self.store.update_incident(
            incident.id,
            state=State.REMEDIATING,
            outcome=f"Approved by {approval.decided_by}; running {approval.action}",
        )

    async def _remediate(self, incident: Incident) -> Incident:
        assert incident.approval_id
        approval = self.store.approval(incident.approval_id)
        # Stable key: if we crash after the server ran the action and retry, the server
        # recognises the key and returns the first result instead of acting again.
        key = f"{incident.id}/{approval.id}"
        servers = self.remediation_servers or stdio_servers(self.settings, ("remediation",))
        async with McpToolRegistry(servers, timeout_seconds=300) as remediation:
            (result,) = await remediation.call_all(
                [
                    ToolCall(
                        id="remediate",
                        name=approval.action,
                        arguments={
                            "service": approval.service,
                            "approval_id": approval.id,
                            "idempotency_key": key,
                        },
                    )
                ]
            )
        await self.notifier.remediated(incident, result.ok, result.content)
        if not result.ok:
            return self._close(
                incident, State.FAILED, f"Remediation failed: {result.content}. Needs a human."
            )
        return self.store.update_incident(
            incident.id, state=State.VERIFYING, outcome=result.content
        )

    async def _verify(self, incident: Incident) -> Incident:
        """Resolved = the incident's alerts are gone and stay gone for settle_seconds."""
        watched = {(a["name"], a["service"]) for a in [incident.alert, *incident.related]}
        deadline = time.monotonic() + self.settings.verify_timeout_seconds
        clear_since: float | None = None
        while time.monotonic() < deadline:
            active = await active_alert_keys(self.http, str(self.settings.prometheus_url))
            if watched & active:
                clear_since = None
            elif clear_since is None:
                clear_since = time.monotonic()
            elif time.monotonic() - clear_since >= self.settle_seconds:
                return self._close(
                    incident,
                    State.RESOLVED,
                    f"{incident.outcome} Alerts cleared and stayed clear for "
                    f"{self.settle_seconds:.0f}s.",
                )
            await asyncio.sleep(self.verify_poll_seconds)
        return self._close(
            incident,
            State.FAILED,
            f"{incident.outcome} But the alerts did not clear within "
            f"{self.settings.verify_timeout_seconds:.0f}s. Needs a human.",
        )

    async def _write_rca(self, incident: Incident) -> Incident:
        text = await draft_rca(incident, self.store.audit_log(incident.id), self.llm)
        path = Path(self.settings.incident_dir) / incident.id / "rca.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.store.audit("agent", "rca_drafted", incident.id, path=str(path))
        incident = self.store.update_incident(incident.id, rca_path=str(path))
        await self.notifier.closed(incident, text)
        return incident

    def _close(self, incident: Incident, state: State, outcome: str) -> Incident:
        return self.store.update_incident(incident.id, state=state, outcome=outcome)


# ------------------------------------------------------------------ watching alerts


def alert_from_api(a: dict) -> Alert:
    labels = a["labels"]
    return Alert(
        name=labels.get("alertname", "?"),
        service=labels.get("service", "?"),
        severity=labels.get("severity", "critical"),
        started_at=a["activeAt"],
        description=a["annotations"].get("description", ""),
    )


def seen_before(store: Store, alert: Alert) -> bool:
    """Has this alert instance (same name, service and start time) been handled already?
    Prometheus keeps activeAt fixed while an alert keeps firing, so this stops one
    long-firing alert from opening a new incident on every poll."""
    key = (alert.name, alert.service, alert.started_at.isoformat())
    for inc in store.recent_incidents(limit=50):
        for a in [inc.alert, *inc.related]:
            started = datetime.fromisoformat(str(a["started_at"]).replace("Z", "+00:00"))
            if (a["name"], a["service"], started.isoformat()) == key:
                return True
    return False


async def poll_once(runner: IncidentRunner, tasks: dict[str, asyncio.Task]) -> None:
    """One look at Prometheus. Firing alerts join the open incident if there is one
    (grouping: one fault usually fires alerts on several services at once), else they
    open a new incident and start handling it in the background."""
    url = str(runner.settings.prometheus_url).rstrip("/") + "/api/v1/alerts"
    resp = await runner.http.get(url, timeout=10)
    resp.raise_for_status()
    for raw in resp.json()["data"]["alerts"]:
        if raw["state"] != "firing":
            continue
        alert = alert_from_api(raw)
        if seen_before(runner.store, alert):
            continue
        data = alert.model_dump(mode="json")
        open_now = runner.store.open_incidents()
        if open_now:
            target = open_now[0]
            runner.store.update_incident(target.id, related=json.dumps([*target.related, data]))
            runner.store.audit("agent", "alert_grouped", target.id, alert=data)
            continue
        incident = runner.store.create_incident(data)
        await runner.notifier.opened(incident)
        tasks[incident.id] = asyncio.create_task(runner.handle(incident.id))


async def watch(runner: IncidentRunner) -> None:
    """Resume unfinished incidents (durability), then poll alerts forever."""
    tasks: dict[str, asyncio.Task] = {}
    for incident in runner.store.open_incidents():
        print(f"resuming {incident.id} from state {incident.state.value}")
        tasks[incident.id] = asyncio.create_task(runner.handle(incident.id))
    while True:
        try:
            await poll_once(runner, tasks)
        except httpx.HTTPError as e:
            print(f"(could not poll Prometheus: {e})", file=sys.stderr)
        for incident_id, task in list(tasks.items()):
            if task.done():
                del tasks[incident_id]
                if task.exception():
                    print(f"{incident_id} crashed: {task.exception()!r}", file=sys.stderr)
        await asyncio.sleep(runner.settings.watch_interval_seconds)


# ------------------------------------------------------------------ CLI


def print_incident(store: Store, incident_id: str) -> None:
    inc = store.incident(incident_id)
    print(f"{inc.id}  {inc.state.value}  {inc.alert['name']}[{inc.alert['service']}]")
    print(f"outcome: {inc.outcome}\nrca: {inc.rca_path}\naudit trail:")
    for a in store.audit_log(incident_id):
        details = ", ".join(f"{k}={v}" for k, v in a["details"].items() if k != "alert")
        print(f"  {a['ts']}  {a['actor']:<20} {a['event']:<20} {details[:120]}")


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    store = Store(settings.incident_db_path)
    if args.cmd in ("approve", "reject"):
        approval = store.decide(args.id, args.cmd == "approve", by=args.by)
        print(f"{approval.id}: {approval.status} by {approval.decided_by}")
        return 0
    if args.cmd == "list":
        for inc in store.recent_incidents():
            print(
                f"{inc.id}  {inc.state.value:<18} {inc.alert['name']}[{inc.alert['service']}]"
                f"  {(inc.outcome or '')[:70]}"
            )
        return 0
    if args.cmd == "show":
        print_incident(store, args.id)
        return 0

    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        runner = IncidentRunner(
            store,
            settings,
            create_llm_client(settings),
            http,
            ConsoleNotifier(store, interactive=args.cmd == "run" and not args.no_prompt),
            tools=args.tools,
        )
        if args.cmd == "watch":
            await watch(runner)
            return 0
        if args.cmd == "resume":
            incident = await runner.handle(args.id)
        else:  # run: one incident from the alert that is firing now
            alert = await alert_from_prometheus(
                http, str(settings.prometheus_url), args.alert, args.service
            )
            incident = store.create_incident(alert.model_dump(mode="json"))
            await runner.notifier.opened(incident)
            incident = await runner.handle(incident.id)
        print_incident(store, incident.id)
        return 0 if incident.state is State.RESOLVED else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="handle the alert that is firing now, end to end")
    run.add_argument("--alert", required=True)
    run.add_argument("--service", required=True)
    run.add_argument("--no-prompt", action="store_true", help="approve via `approve` instead")
    for p in (
        run,
        sub.add_parser("watch", help="poll alerts and handle incidents"),
        resume := sub.add_parser("resume", help="continue an unfinished incident"),
    ):
        p.add_argument("--tools", choices=("local", "mcp"), default="local")
    resume.add_argument("id")
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("id", help="approval id, e.g. APR-1a2b3c4d5e")
        p.add_argument("--by", default="cli-user", help="who decided (for the audit log)")
    sub.add_parser("list")
    show = sub.add_parser("show")
    show.add_argument("id")
    return asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
