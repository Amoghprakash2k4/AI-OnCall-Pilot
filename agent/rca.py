"""Draft a root-cause analysis (RCA, a.k.a. postmortem) for a closed incident.

One LLM call turns the facts we already have (alert, the agent's diagnosis and
evidence, the approval and remediation audit trail, the outcome) into the usual RCA
sections. It is a DRAFT for a human to review: the prompt forbids inventing facts, and
the timeline comes from the audit log, not from the model's memory. If the LLM call fails,
a plain template with the same facts is written instead, so every incident gets one.
"""

import json

from agent.llm.base import LLMClient, Message
from agent.llm.errors import LLMError
from agent.store import Incident

RCA_SYSTEM = """\
You write incident root-cause analysis (RCA) drafts for an SRE team. Use ONLY the facts \
given: the alert, the investigation (diagnosis, evidence, tool calls), and the audit log \
(approvals, remediation, outcome) with timestamps. Never invent numbers, times, people or \
causes; if something is unknown, write "unknown" or list it under open questions.

Write Markdown with exactly these sections:
# <one-line title>
**Status:** <resolved/escalated/failed> · **Severity:** <alert's> · **Duration:** <or unknown>
## Summary            (3-4 sentences for a manager: impact, cause, fix)
## Timeline (UTC)     (bullet list from the audit log and alert times)
## Root cause         (what broke and why; the evidence that shows it)
## Resolution         (what was done, who approved it, whether it worked)
## What went well / what didn't
## Action items       (3-5 concrete follow-ups, each with a suggested owner team)
## Open questions"""


def facts(incident: Incident, audit: list[dict]) -> str:
    run = incident.run or {}
    calls = [
        f"- step {s['step']}: " + ", ".join(c["name"] for c in s.get("tool_calls", []))
        for s in run.get("steps", [])
    ]
    timeline = [
        f"- {a['ts']} [{a['actor']}] {a['event']} {json.dumps(a['details'], default=str)[:300]}"
        for a in audit
    ]
    return (
        f"## Incident {incident.id} (final state: {incident.state.value})\n"
        f"Outcome: {incident.outcome or 'n/a'}\n\n"
        f"## Alert\n{json.dumps(incident.alert, indent=2, default=str)}\n"
        f"Related alerts in this incident: {json.dumps(incident.related, default=str)}\n\n"
        f"## Agent diagnosis\n{json.dumps(run.get('diagnosis'), indent=2)}\n\n"
        f"## Investigation steps ({len(calls)})\n" + "\n".join(calls) + "\n\n"
        "## Audit log\n" + "\n".join(timeline)
    )


def template_rca(incident: Incident, audit: list[dict], error: str | None = None) -> str:
    """No-LLM fallback: the same facts, in the RCA layout, clearly marked."""
    d = (incident.run or {}).get("diagnosis") or {}
    lines = [
        f"# Incident {incident.id}: {incident.alert.get('name')} on "
        f"{incident.alert.get('service')}",
        f"**Status:** {incident.state.value} · **Severity:** {incident.alert.get('severity')}",
        "",
        "> Template RCA (the LLM draft could not be generated"
        + (f": {error}" if error else "")
        + "). Facts only; please complete by hand.",
        "",
        "## Summary",
        d.get("root_cause", "unknown"),
        "",
        "## Timeline (UTC)",
        *[f"- {a['ts']} {a['actor']}: {a['event']}" for a in audit],
        "",
        "## Root cause",
        f"{d.get('root_cause', 'unknown')} (service: {d.get('root_cause_service')}, "
        f"category: {d.get('category')}, confidence {d.get('confidence')})",
        "",
        "Evidence:",
        *[f"- {e}" for e in d.get("evidence", [])],
        "",
        "## Resolution",
        incident.outcome or "unknown",
        "",
        "## Action items",
        f"- {d.get('suggested_fix', 'investigate')}",
    ]
    return "\n".join(lines) + "\n"


async def draft_rca(incident: Incident, audit: list[dict], llm: LLMClient) -> str:
    try:
        reply = await llm.generate(
            RCA_SYSTEM, [Message.user(facts(incident, audit))], temperature=0.2
        )
        if reply.text.strip().startswith("#"):
            return reply.text.strip() + "\n"
        return template_rca(incident, audit, "the model's reply was not Markdown")
    except LLMError as e:
        return template_rca(incident, audit, f"{type(e).__name__}")
