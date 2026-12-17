"""The fix_resolved eval (Milestone 6): does the whole loop actually fix the incident?

    caffeinate -i uv run python -m eval.fix --name fix-flash-lite
    uv run python -m eval.fix --name smoke --scenarios payment_down

For each scenario: inject the fault, wait for its alert, open an incident and run the full
workflow (investigate -> propose -> approve -> remediate -> verify) with auto-approval,
then record what happened. Always undo the fault afterwards (a no-op if the fix worked).

Per scenario we record:
    proposed        the action the agent proposed, as "action(service)", or "none"
    action_correct  proposed is one of the scenario's expected.actions
    fix_resolved    the outcome is right: an expected action ran and the alert cleared
                    and stayed clear; or, where the right answer is "none", the agent
                    escalated to a human without touching anything
    time_to_resolve seconds from the alert firing to the incident's resolved state

Auto-approval replaces the human click, so this measures the agent and the remediation,
not reaction time. Each scenario gets its own incident DB: the rate limit (3 actions per
service per hour) is a real safety guard, and four payment restarts in one eval would
otherwise trip it. Resumable: scenarios already in fix_results.jsonl are skipped.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import BaseModel

from agent.config import get_settings
from agent.incident import ConsoleNotifier, IncidentRunner
from agent.llm.factory import create_llm_client
from agent.store import State, Store
from eval.run import RESULTS, current_alert
from faults.actions import FaultError, run_actions, wait_for_alert, wait_for_quiet
from faults.scenario import Scenario, load_scenarios


class FixRow(BaseModel):
    scenario_id: str
    incident_id: str
    expected: list[str]
    proposed: str
    action_correct: bool
    final_state: str
    fix_resolved: bool
    time_to_resolve_s: float | None
    steps: int
    tokens: int
    outcome: str
    model: str
    ts: datetime


def proposed_of(run: dict | None) -> str:
    p = ((run or {}).get("diagnosis") or {}).get("proposed_action")
    return f"{p['action']}({p['service']})" if p else "none"


def score(s: Scenario, incident_id: str, store: Store, t0: datetime, model: str) -> FixRow:
    inc = store.incident(incident_id)
    proposed = proposed_of(inc.run)
    action_correct = proposed in s.expected.actions
    if proposed == "none":  # escalating is right only when no action is expected
        fixed = action_correct and inc.state is State.ESCALATED
    else:
        fixed = action_correct and inc.state is State.RESOLVED
    resolved_at = next(
        (
            datetime.fromisoformat(a["ts"])
            for a in store.audit_log(incident_id)
            if a["event"] == "state_changed" and a["details"].get("to") == "resolved"
        ),
        None,
    )
    run = inc.run or {}
    return FixRow(
        scenario_id=s.id,
        incident_id=incident_id,
        expected=s.expected.actions,
        proposed=proposed,
        action_correct=action_correct,
        final_state=inc.state.value,
        fix_resolved=fixed,
        time_to_resolve_s=(resolved_at - t0).total_seconds() if resolved_at else None,
        steps=len(run.get("steps", [])),
        tokens=run.get("input_tokens", 0) + run.get("output_tokens", 0),
        outcome=inc.outcome or "",
        model=model,
        ts=datetime.now(UTC),
    )


def read_rows(path: Path) -> list[FixRow]:
    if not path.exists():
        return []
    return [FixRow.model_validate_json(line) for line in path.read_text().splitlines() if line]


def report(rows: list[FixRow]) -> str:
    n = len(rows)
    if not n:
        return "No rows yet.\n"
    times = sorted(r.time_to_resolve_s for r in rows if r.time_to_resolve_s is not None)
    median = f"{times[len(times) // 2]:.0f}s" if times else "n/a"
    lines = [
        f"# fix_resolved eval: {rows[0].model}",
        "",
        f"- **fix_resolved: {sum(r.fix_resolved for r in rows)}/{n}** "
        f"({sum(r.fix_resolved for r in rows) / n:.0%})",
        f"- right action proposed: {sum(r.action_correct for r in rows)}/{n}",
        f"- median time from alert to resolved: {median} (auto-approved; includes the "
        "60 s the alerts must stay clear)",
        "",
        "| scenario | expected | proposed | final state | fixed | time | outcome |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        t = f"{r.time_to_resolve_s:.0f}s" if r.time_to_resolve_s is not None else "-"
        lines.append(
            f"| {r.scenario_id} | {', '.join(r.expected)} | {r.proposed} | {r.final_state} | "
            f"{'✅' if r.fix_resolved else '❌'} | {t} | {r.outcome[:90].replace('|', '/')} |"
        )
    return "\n".join(lines) + "\n"


async def run_one(s: Scenario, out: Path, args: argparse.Namespace, http, llm) -> FixRow | None:
    settings = get_settings()
    history = out / "deploys" / f"{s.id}.jsonl"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.unlink(missing_ok=True)
    db = out / "state" / f"{s.id}.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.unlink(missing_ok=True)
    settings = settings.model_copy(
        update={
            "deploy_history_path": history,  # the agent and the rollback read this log
            "incident_db_path": db,
            "incident_dir": out / "incidents",
            "agent_runs_dir": out / "runs",
            "agent_max_steps": args.max_steps,
        }
    )
    store = Store(db)
    prometheus = str(settings.prometheus_url)
    print(f"\n=== {s.id}: {s.title}\n  injecting...", flush=True)
    try:
        await run_actions(s.inject, http, history)
        t0 = datetime.now(UTC)
        if not s.alert.synthetic:
            await wait_for_alert(
                http, prometheus, s.alert.name, s.alert.service, s.alert.timeout_seconds
            )
        alert = await current_alert(http, settings, s, t0)
        incident = store.create_incident(alert.model_dump(mode="json"))
        runner = IncidentRunner(
            store,
            settings,
            llm,
            http,
            ConsoleNotifier(store),
            tools=args.tools,
            auto_approve_by="eval-auto-approve",
        )
        await runner.notifier.opened(incident)
        await runner.handle(incident.id)
        return score(s, incident.id, store, alert.started_at, llm.model)
    except FaultError as e:
        print(f"  SKIPPED: fault did not produce its alert: {e}", file=sys.stderr)
        return None
    finally:
        print("  undoing, waiting for alerts to clear...", flush=True)
        await run_actions(s.undo, http, history)
        await wait_for_quiet(http, prometheus, settle=args.cooldown)


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    out = RESULTS / args.name
    out.mkdir(parents=True, exist_ok=True)
    results = out / "fix_results.jsonl"
    done = {r.scenario_id for r in read_rows(results)}
    llm = create_llm_client(settings)
    print(f"agent: {llm.provider}/{llm.model}; results: {results} ({len(done)} done)")
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        await wait_for_quiet(http, str(settings.prometheus_url), timeout=120, settle=0)
        for s in load_scenarios(ids=args.scenarios):
            if s.id in done:
                continue
            row = await run_one(s, out, args, http, llm)
            if row is None:
                continue
            with results.open("a") as f:
                f.write(row.model_dump_json() + "\n")
            print(
                f"  -> proposed {row.proposed}, {row.final_state}, fix_resolved={row.fix_resolved}",
                flush=True,
            )
            if "LLM error" in row.outcome:
                print("STOPPED: the agent's LLM failed (quota?). Rerun to resume.", file=sys.stderr)
                return 2
    text = report(read_rows(results))
    (out / "fix_report.md").write_text(text)
    print("\n" + text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True, help="results folder, e.g. fix-flash-lite")
    parser.add_argument("--scenarios", nargs="*", help="scenario ids (default: all)")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--tools", choices=("local", "mcp"), default="local")
    parser.add_argument("--cooldown", type=float, default=30, help="quiet seconds between")
    return asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
