# Slack setup (about 3 minutes)

1. https://api.slack.com/apps → **Create New App** → **From a manifest** → pick your
   workspace → paste `manifest.yaml` → Create.
2. **Basic Information → App-Level Tokens → Generate**: name it `socket`, add scope
   `connections:write` → copy the `xapp-...` token → `SLACK_APP_TOKEN` in `.env`.
3. **Install App → Install to Workspace** → copy the *Bot User OAuth Token* `xoxb-...`
   → `SLACK_BOT_TOKEN` in `.env`.
4. In Slack, create a channel (e.g. `#oncall-demo`), type `/invite @oncall-copilot`.
   Channel details → copy the channel ID (`C0...`) → `SLACK_CHANNEL_ID` in `.env`.
5. Optional: `SLACK_APPROVER_IDS=U0123,U0456` (your member ID: profile → ⋯ → Copy member ID)
   so only those people can approve actions.
6. `make up`, then `make slack`, then break something: `make inject F=payment_down ARGS=--keep`.
