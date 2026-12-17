"""Slack messages as Block Kit JSON. Pure functions: easy to test, no Slack needed.

Block Kit is Slack's layout format: a message is a list of blocks (section, context,
actions, ...). An "actions" block holds buttons; clicking one sends us an event with the
button's action_id and value (here: the approval id).
"""

from agent.agent import StepRecord
from agent.models import Diagnosis
from agent.store import Approval, Incident, State

APPROVE = "approve_action"
REJECT = "reject_action"

STATE_ICON = {
    State.INVESTIGATING: ":mag:",
    State.AWAITING_APPROVAL: ":raised_hand:",
    State.REMEDIATING: ":wrench:",
    State.VERIFYING: ":hourglass_flowing_sand:",
    State.RESOLVED: ":large_green_circle:",
    State.ESCALATED: ":large_orange_circle:",
    State.FAILED: ":red_circle:",
}


def section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text[:2900]}]}


def header_text(incident: Incident) -> str:
    a = incident.alert
    return (
        f"{STATE_ICON[incident.state]} *{incident.id}*: `{a['name']}` on *{a['service']}* "
        f"· _{incident.state.value.replace('_', ' ')}_"
    )


def incident_header(incident: Incident) -> list[dict]:
    """The top-level message; updated in place as the state changes."""
    blocks = [section(header_text(incident)), context(incident.alert.get("description", ""))]
    if incident.outcome:
        blocks.append(context(incident.outcome))
    return blocks


def step_line(step: StepRecord) -> str:
    calls = ", ".join(f"`{c.name}`" + ("" if c.ok else " :x:") for c in step.tool_calls)
    return f"step {step.step}: {calls or step.note or '(thinking)'}"


def diagnosis_blocks(d: Diagnosis, approval: Approval | None) -> list[dict]:
    evidence = "\n".join(f"• {e}" for e in d.evidence)
    blocks = [
        section(
            f":compass: *Root cause* ({d.category.value}, confidence {d.confidence:.2f}, "
            f"service `{d.root_cause_service}`)\n{d.root_cause}"
        ),
        section(f"*Evidence*\n{evidence}"),
    ]
    if approval is None:
        blocks.append(
            section(
                f":raising_hand: *No safe automatic action. Needs a human.*\n"
                f"Suggested: {d.suggested_fix}"
            )
        )
        return blocks
    blocks += [
        section(
            f":hammer_and_wrench: *Proposed:* `{approval.action}({approval.service})`\n"
            f"{approval.reason}\n_Fix risk: {d.fix_risk.value}. Approval `{approval.id}` "
            f"expires {approval.expires_at:%H:%M} UTC._"
        ),
        {
            "type": "actions",
            "block_id": f"approval:{approval.id}",
            "elements": [
                {
                    "type": "button",
                    "action_id": APPROVE,
                    "value": approval.id,
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Approve"},
                    "confirm": {
                        "title": {"type": "plain_text", "text": "Run this action?"},
                        "text": {
                            "type": "plain_text",
                            "text": f"{approval.action} on {approval.service}",
                        },
                        "confirm": {"type": "plain_text", "text": "Run it"},
                        "deny": {"type": "plain_text", "text": "Cancel"},
                    },
                },
                {
                    "type": "button",
                    "action_id": REJECT,
                    "value": approval.id,
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "Reject"},
                },
            ],
        },
    ]
    return blocks


def decision_text(approval: Approval) -> str:
    icon = ":white_check_mark:" if approval.status in ("approved", "used") else ":x:"
    who = approval.decided_by or "?"
    who = f"<@{who.removeprefix('slack:')}>" if who.startswith("slack:") else who
    return f"{icon} `{approval.action}({approval.service})` *{approval.status}* by {who}"
