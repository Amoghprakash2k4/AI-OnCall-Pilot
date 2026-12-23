"""The public live demo: a web console where a visitor breaks the system and watches the
agent investigate, approves the fix, and sees the service recover.

    uv run python -m demo                    # http://127.0.0.1:8000
    uv run python -m demo.recordings export  # rebuild demo/recordings/ from the fix eval

Pieces:
    settings.py    DEMO_* settings (access code, daily cap, which scenarios)
    limits.py      who may start a run, and how often (the LLM quota is shared)
    hub.py         fan-out of events to every open browser tab (Server-Sent Events)
    live.py        one live run: inject -> alert -> IncidentRunner -> approve -> reset
    recordings.py  recorded real runs, replayed when live runs are not available
    server.py      the aiohttp web server and its JSON API
    static/        the page (plain HTML, CSS and JS; no build step)

Nothing here changes how the agent or the guard work: a live run uses the same
IncidentRunner, the same read-only tools and the same remediation server as the CLI.
The only new path is the Approve button, which records a human decision in the store,
exactly like the Slack button does.
"""
