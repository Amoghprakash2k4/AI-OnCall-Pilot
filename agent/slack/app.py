"""The Slack app: button handlers + the alert watcher, in one process.

uv run python -m agent.slack
"""

import asyncio
import sys

import httpx

from agent.config import Settings, get_settings
from agent.incident import IncidentRunner, watch
from agent.llm.factory import create_llm_client
from agent.slack import blocks
from agent.slack.notifier import SlackNotifier
from agent.store import Store


def decide_from_slack(
    store: Store, approval_id: str, user_id: str, approved: bool, approvers: set[str]
) -> tuple[bool, str]:
    """Record a button click. Returns (ok, text to show). Only listed approvers may
    decide (if a list is configured); each approval can be decided once."""
    if approvers and user_id not in approvers:
        return False, f"<@{user_id}> is not allowed to approve remediation actions."
    try:
        approval = store.decide(approval_id, approved, by=f"slack:{user_id}")
    except (KeyError, ValueError) as e:
        return False, f"Could not record the decision: {e}"
    return True, blocks.decision_text(approval)


def build_app(settings: Settings, store: Store):
    from slack_bolt.async_app import AsyncApp  # imported here: only needed with Slack

    app = AsyncApp(token=settings.slack_bot_token.get_secret_value())
    approvers = {u.strip() for u in settings.slack_approver_ids.split(",") if u.strip()}

    async def on_click(ack, body, client, approved: bool) -> None:
        await ack()  # Slack requires an answer within 3 seconds
        approval_id = body["actions"][0]["value"]
        user = body["user"]["id"]
        ok, text = decide_from_slack(store, approval_id, user, approved, approvers)
        if not ok:
            await client.chat_postEphemeral(channel=body["channel"]["id"], user=user, text=text)
            return
        # Replace the buttons with the decision, so nobody clicks twice.
        msg_blocks = [b for b in body["message"]["blocks"] if b.get("type") != "actions"]
        await client.chat_update(
            channel=body["channel"]["id"],
            ts=body["message"]["ts"],
            text=text,
            blocks=[*msg_blocks, blocks.section(text)],
        )

    @app.action(blocks.APPROVE)
    async def approve(ack, body, client) -> None:
        await on_click(ack, body, client, approved=True)

    @app.action(blocks.REJECT)
    async def reject(ack, body, client) -> None:
        await on_click(ack, body, client, approved=False)

    return app


async def main_async() -> int:
    settings = get_settings()
    missing = [
        n
        for n in ("slack_bot_token", "slack_app_token", "slack_channel_id")
        if not getattr(settings, n)
    ]
    if missing:
        print(
            "Missing in .env: "
            + ", ".join(n.upper() for n in missing)
            + " (setup: agent/slack/README.md)",
            file=sys.stderr,
        )
        return 2
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

    store = Store(settings.incident_db_path)
    app = build_app(settings, store)
    handler = AsyncSocketModeHandler(app, settings.slack_app_token.get_secret_value())
    await handler.connect_async()  # background WebSocket: button clicks arrive here
    print(f"Connected to Slack; posting incidents to {settings.slack_channel_id}")
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        runner = IncidentRunner(
            store,
            settings,
            create_llm_client(settings),
            http,
            SlackNotifier(app.client, settings.slack_channel_id, store),
        )
        try:
            await watch(runner)
        finally:
            await handler.close_async()
    return 0


def main() -> int:
    return asyncio.run(main_async())
