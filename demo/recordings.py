"""Recorded real runs, replayed on the page when a live run isn't possible (no access
code, daily cap reached, or the visitor doesn't want to wait ~5 minutes).

A recording is the same list of events a live run publishes (see live.py), rebuilt
from what the fix_resolved eval saved for each scenario: the incident row (with the
agent's full RunRecord), the approval, the execution, the audit trail and the RCA draft.
Nothing is written by hand, so a replay shows exactly what the agent did on 2026-12-17.
The one difference from a live run: in the eval the approval was automatic, and the
replay says so ("eval-auto-approve").

    uv run python -m demo.recordings export [--from eval/results/fix-flash-lite]
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.agent import StepRecord
from agent.store import Approval
from demo.live import approval_event, scenario_info, step_event
from demo.settings import DemoSettings
from faults.scenario import load_scenarios

DEFAULT_SOURCE = Path("eval/results/fix-flash-lite")


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _rows(db: sqlite3.Connection, sql: str) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(sql)]


def build(scenario_id: str, source: Path) -> dict[str, Any]:
    """One scenario's recording: {"scenario", "recorded_at", "model", "events"}."""
    (scenario,) = load_scenarios(ids=[scenario_id])
    db = sqlite3.connect(source / "state" / f"{scenario_id}.db")
    db.row_factory = sqlite3.Row
    (incident,) = _rows(db, "SELECT * FROM incidents")
    approvals = _rows(db, "SELECT * FROM approvals")
    executions = _rows(db, "SELECT * FROM executions")
    audit = _rows(db, "SELECT * FROM audit ORDER BY id")
    run = json.loads(incident["run_json"])
    alert = json.loads(incident["alert_json"])

    opened = _ts(incident["created_at"])

    def t(when: datetime) -> int:
        """Seconds since the incident opened, +5 s for the inject/alert preamble. Whole
        seconds, because the audit log stores whole seconds."""
        return 5 + int((when - opened).total_seconds())

    events: list[dict[str, Any]] = []
    for row in audit:
        details = json.loads(row["details"])
        events.append(
            {
                "type": "audit",
                "t": t(_ts(row["ts"])),
                "ts": row["ts"],
                "actor": row["actor"],
                "event": row["event"],
                "details": {k: v for k, v in details.items() if k not in ("alert", "path")},
            }
        )
    events += [
        {"type": "run", "t": 0, "scenario": scenario_info(scenario)},
        {"type": "phase", "t": 0, "phase": "injecting"},
        {"type": "phase", "t": 1, "phase": "waiting_alert", **scenario.alert.model_dump()},
        {"type": "alert", "t": 4, "alert": alert},
        {"type": "phase", "t": 5, "phase": "investigating", "incident_id": incident["id"]},
    ]
    # Steps carry durations, not timestamps. Spread them over the investigation in
    # proportion to their durations (the rest of the time was call pacing).
    steps = [StepRecord.model_validate(raw) for raw in run["steps"]]
    durations = [s.llm_latency_ms + sum(c.latency_ms for c in s.tool_calls) for s in steps]
    start, finished = t(_ts(run["started_at"])), t(_ts(run["finished_at"]))
    elapsed = 0.0
    for step, duration in zip(steps, durations, strict=True):
        elapsed += duration
        at = start + (finished - start) * elapsed / (sum(durations) or 1)
        events.append({"type": "step", "t": round(at, 1), **step_event(step)})
    approval = approvals[0] if approvals else None
    events.append(
        {
            "type": "diagnosis",
            "t": finished,
            "diagnosis": run["diagnosis"],
            "approval": approval_event(Approval.model_validate(approval)) if approval else None,
        }
    )
    if approval:
        events.append({"type": "phase", "t": finished, "phase": "awaiting_approval"})
        decided = (
            max(finished, t(_ts(approval["decided_at"]))) if approval["decided_at"] else finished
        )
        status = "approved" if approval["status"] == "used" else approval["status"]
        events.append(
            {"type": "decision", "t": decided, "status": status, "by": approval["decided_by"]}
        )
        if status == "approved":
            events.append({"type": "phase", "t": decided, "phase": "remediating"})
    for ex in executions:
        done = t(_ts(ex["finished_at"] or ex["started_at"]))
        ok = ex["status"] == "succeeded"
        events.append({"type": "remediation", "t": done, "ok": ok, "output": ex["output"] or ""})
        if ok:
            events.append({"type": "phase", "t": done, "phase": "verifying"})
    closed_at = max(e["t"] for e in events) + 1
    rca = Path(incident["rca_path"]).read_text() if incident["rca_path"] else ""
    events.append(
        {
            "type": "closed",
            "t": closed_at,
            "state": incident["state"],
            "outcome": incident["outcome"],
            "rca": rca,
        }
    )
    events.append({"type": "phase", "t": closed_at + 1, "phase": "done"})
    # Audit timestamps are whole seconds, so a row often shares its second with the
    # diagnosis. Within one second, rows that lead up to the decision go first and rows
    # that follow it (approved, remediating, ...) go last: the page pauses at the
    # diagnosis for the visitor to decide, and must not show the eval's decision before.
    events.sort(key=lambda e: (e["t"], _rank(e)))  # stable for equal keys

    return {
        "scenario": scenario_id,
        "recorded_at": run["started_at"],
        "model": f"{run['provider']}/{run['model']}",
        "events": events,
    }


BEFORE_DECISION = {"incident_opened", "approval_requested"}


def _rank(event: dict[str, Any]) -> int:
    """Order within one second: 0 = before the main events, 1 = main, 2 = after them."""
    if event["type"] != "audit":
        return 1
    if event["event"] in BEFORE_DECISION:
        return 0
    if event["event"] == "state_changed" and event["details"].get("to") == "awaiting_approval":
        return 0
    return 2


def load(directory: Path, scenario_id: str) -> dict[str, Any] | None:
    path = directory / f"{scenario_id}.json"
    return json.loads(path.read_text()) if path.exists() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build demo/recordings/ from a fix eval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    export = sub.add_parser("export")
    export.add_argument("--from", dest="source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args(argv)
    demo = DemoSettings()
    demo.recordings_dir.mkdir(parents=True, exist_ok=True)
    for scenario_id in demo.scenarios:
        recording = build(scenario_id, args.source)
        out = demo.recordings_dir / f"{scenario_id}.json"
        out.write_text(json.dumps(recording, indent=1) + "\n")
        print(f"{out}: {len(recording['events'])} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
