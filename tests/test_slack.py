"""Slack layer without Slack: Block Kit builders, the button decision, the notifier."""

from pathlib import Path

import pytest

from agent.config import Settings
from agent.models import Diagnosis
from agent.slack import blocks
from agent.slack.app import decide_from_slack
from agent.slack.notifier import SlackNotifier
from agent.store import State, Store

DIAG = Diagnosis(
    root_cause="payment-service is down",
    root_cause_service="payment-service",
    category="downstream_failure",
    confidence=0.9,
    evidence=["health: up=0"],
    suggested_fix="restart it",
    fix_risk="low",
)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db")


def pending(store: Store):
    inc = store.create_incident(
        {
            "name": "HighErrorRate",
            "service": "gateway-service",
            "description": "99% 5xx",
            "started_at": "2026-12-17",
        }
    )
    return inc, store.request_approval(inc.id, "restart_service", "payment-service", "down", 15)


def test_diagnosis_blocks_carry_the_approval_id_and_a_confirm_dialog(store: Store) -> None:
    _, approval = pending(store)
    (actions,) = [b for b in blocks.diagnosis_blocks(DIAG, approval) if b["type"] == "actions"]
    approve, reject = actions["elements"]
    assert (approve["action_id"], approve["value"]) == (blocks.APPROVE, approval.id)
    assert (reject["action_id"], reject["value"]) == (blocks.REJECT, approval.id)
    assert "restart_service on payment-service" in approve["confirm"]["text"]["text"]


def test_no_buttons_without_a_safe_action() -> None:
    out = blocks.diagnosis_blocks(DIAG, None)
    assert not any(b["type"] == "actions" for b in out)
    assert "Needs a human" in str(out)


def test_button_click_records_decision_once(store: Store) -> None:
    _, approval = pending(store)
    ok, text = decide_from_slack(store, approval.id, "U111", True, approvers=set())
    assert ok and "approved" in text and "<@U111>" in text
    assert store.approval(approval.id).decided_by == "slack:U111"
    ok, text = decide_from_slack(store, approval.id, "U222", False, approvers=set())
    assert not ok and "already approved" in text  # a second click changes nothing


def test_only_listed_approvers_can_decide(store: Store) -> None:
    _, approval = pending(store)
    ok, text = decide_from_slack(store, approval.id, "U999", True, approvers={"U111"})
    assert not ok and "not allowed" in text
    assert store.approval(approval.id).status == "pending"


class FakeSlack:
    def __init__(self, upload_fails: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.upload_fails = upload_fails

    async def chat_postMessage(self, **kw):  # noqa: N802  (Slack SDK method names)
        self.calls.append(("post", kw))
        return {"ts": "1700000000.000100"}

    async def chat_update(self, **kw):
        self.calls.append(("update", kw))

    async def files_upload_v2(self, **kw):
        if self.upload_fails:
            raise RuntimeError("missing_scope")
        self.calls.append(("upload", kw))


async def test_notifier_threads_everything_under_the_incident_message(store: Store) -> None:
    inc, approval = pending(store)
    slack = FakeSlack(upload_fails=True)
    n = SlackNotifier(slack, "C123", store)
    await n.opened(inc)
    assert store.incident(inc.id).slack_ts == "1700000000.000100"
    await n.diagnosed(inc, DIAG, approval)
    inc = store.update_incident(
        inc.id, state=State.RESOLVED, outcome="restarted", rca_path="x/rca.md"
    )
    await n.closed(inc, "# RCA\nbody")
    posts = [kw for kind, kw in slack.calls if kind == "post"]
    assert posts[0].get("thread_ts") is None  # the top-level incident message
    assert all(p["thread_ts"] == "1700000000.000100" for p in posts[1:])
    assert "RCA draft" in posts[-1]["text"]  # upload failed -> text fallback
    updates = [kw for kind, kw in slack.calls if kind == "update"]
    assert ":large_green_circle:" in updates[-1]["text"]


def test_blank_slack_settings_count_as_unset() -> None:
    s = Settings(_env_file=None, slack_bot_token="", slack_app_token=" ", slack_channel_id="")
    assert s.slack_bot_token is None and s.slack_app_token is None and s.slack_channel_id is None
