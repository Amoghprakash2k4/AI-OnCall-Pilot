"""get_recent_deploys: what changed recently (deploys/history.jsonl)."""

import json
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from agent.tools.base import ServiceName, ToolContext, ToolError, fmt_ago


class RecentDeploysInput(BaseModel):
    minutes_back: int = Field(default=60, ge=1, le=1440)
    service: ServiceName | None = Field(default=None, description="Only this service; null = all.")


async def get_recent_deploys(ctx: ToolContext, args: RecentDeploysInput) -> str:
    """List deploys (new version and/or config change) in the time window, newest first,
    with the old -> new version and the changed config keys. Recent change is the most
    common cause of incidents: check this early, and compare deploy times with when
    the problem started.
    """
    path = ctx.settings.deploy_history_path
    if not path.exists():
        return f"No deploy history recorded ({path} does not exist): no deploys known."
    now = ctx.now()
    cutoff = now - timedelta(minutes=args.minutes_back)
    rows = []
    try:
        for line in path.read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except json.JSONDecodeError as e:
        raise ToolError(f"Deploy history {path} is not valid JSONL: {e}") from e

    recent = []
    for row in rows:
        ts = datetime.fromisoformat(row["timestamp"])
        if ts >= cutoff and (args.service is None or row["service"] == args.service):
            recent.append((ts, row))
    scope = args.service or "any service"
    if not recent:
        latest = max((datetime.fromisoformat(r["timestamp"]) for r in rows), default=None)
        tail = f" The latest deploy was {fmt_ago(latest, now)}." if latest else ""
        return f"No deploys of {scope} in the last {args.minutes_back}m.{tail}"
    lines = [f"{len(recent)} deploys of {scope} in the last {args.minutes_back}m (newest first):"]
    for ts, row in sorted(recent, key=lambda item: item[0], reverse=True):
        changes = ", ".join(f"{k}={v}" for k, v in row.get("changed_config", {}).items())
        lines.append(
            f"- {ts.strftime('%H:%M:%SZ')} ({fmt_ago(ts, now)}) {row['service']} "
            f"{row.get('previous_version', '?')} -> {row['version']}"
            + (f"; config changed: {changes}" if changes else "; no config change")
        )
    return "\n".join(lines)
