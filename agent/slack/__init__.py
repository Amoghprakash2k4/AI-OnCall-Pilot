"""Slack front end for incidents (Milestone 6): Bolt app in Socket Mode.

    uv run python -m agent.slack        # needs SLACK_BOT_TOKEN, SLACK_APP_TOKEN, SLACK_CHANNEL_ID

Socket Mode: the bot opens an outbound WebSocket to Slack, so Slack can deliver button
clicks without a public URL (no ngrok, no inbound firewall hole). Setup: README.md here.
"""
