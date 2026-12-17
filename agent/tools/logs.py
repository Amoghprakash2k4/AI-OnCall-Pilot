"""search_logs: find log lines in Loki and group repeated messages."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from agent.tools.base import (
    ServiceName,
    ToolContext,
    ToolError,
    fmt_time,
    template_of,
    truncate,
)

SCAN_LIMIT = 500  # raw lines fetched from Loki per call
MAX_LINE_CHARS = 300
RE2_SPECIAL = set(r"\.+*?()|[]{}^$")


class SearchLogsInput(BaseModel):
    service: ServiceName
    query: str = Field(
        default="",
        description="Text the log line must contain (case-insensitive), e.g. 'timeout', "
        "'CircuitBreaker', 'Hikari'. Empty = any line.",
    )
    level: Literal["error", "warn", "info"] | None = Field(
        default=None, description="Only lines of this level. Use 'error' first when debugging."
    )
    minutes_back: int = Field(default=15, ge=1, le=180)
    limit: int = Field(default=30, ge=1, le=30, description="Max distinct messages to return.")


@dataclass
class _Group:
    count: int
    first: datetime
    last: datetime
    level: str
    example: str
    trace_id: str


async def search_logs(ctx: ToolContext, args: SearchLogsInput) -> str:
    """Search one service's logs. Identical messages (ignoring numbers and ids) are
    grouped, with a count and first/last time, so you see the PATTERNS: e.g.
    "412x CircuitBreaker 'payment-service' is OPEN". Each group includes one example
    trace id, which you can look for in get_slow_traces output.
    """
    logql = _build_logql(args)
    end = ctx.now()
    start = end - timedelta(minutes=args.minutes_back)
    url = str(ctx.settings.loki_url).rstrip("/") + "/loki/api/v1/query_range"
    params = {
        "query": logql,
        "start": _ns(start),
        "end": _ns(end),
        "limit": SCAN_LIMIT,
        "direction": "backward",
    }
    try:
        resp = await ctx.http.get(url, params=params)
    except httpx.HTTPError as e:
        raise ToolError(f"Could not reach Loki at {url}: {e}") from e
    if resp.status_code != 200:
        raise ToolError(f"Loki error {resp.status_code}: {resp.text[:300]}")

    groups: dict[str, _Group] = {}
    total = 0
    for stream in resp.json()["data"]["result"]:
        labels = stream.get("stream", {})
        level = (labels.get("detected_level") or labels.get("severity_text") or "?").upper()
        for ts_ns, line in stream["values"]:
            total += 1
            ts = datetime.fromtimestamp(int(ts_ns) / 1e9, UTC)
            key = f"{level}|{template_of(line)}"
            g = groups.get(key)
            if g is None:
                groups[key] = _Group(1, ts, ts, level, line, labels.get("trace_id", ""))
            else:
                g.count += 1
                if ts < g.first:
                    g.first = ts
                if ts > g.last:
                    g.last, g.example = ts, line
                    g.trace_id = labels.get("trace_id", g.trace_id)

    where = (
        f"{args.service}"
        + (f" level={args.level}" if args.level else "")
        + (f' containing "{args.query}"' if args.query else "")
    )
    if not groups:
        return f"No log lines for {where} in the last {args.minutes_back}m (LogQL: {logql})."
    shown = sorted(groups.values(), key=lambda g: g.count, reverse=True)[: args.limit]
    more = "at least " if total >= SCAN_LIMIT else ""
    lines = [
        f"{more}{total} lines for {where} in the last {args.minutes_back}m, "
        f"{len(groups)} distinct messages (most frequent first):"
    ]
    for g in shown:
        span = fmt_time(g.last) if g.count == 1 else f"{fmt_time(g.first)}-{fmt_time(g.last)}"
        trace = f" trace={g.trace_id}" if g.trace_id else ""
        lines.append(f"- {g.count}x {span} {g.level} {truncate(g.example, MAX_LINE_CHARS)}{trace}")
    if len(groups) > len(shown):
        lines.append(f"({len(groups) - len(shown)} rarer messages not shown)")
    return "\n".join(lines)


def _build_logql(args: SearchLogsInput) -> str:
    logql = f'{{service_name="{args.service}"}}'
    if args.query:
        regex = "".join("\\" + c if c in RE2_SPECIAL else c for c in args.query)
        logql += f' |~ "(?i){_go_string(regex)}"'
    if args.level:
        logql += f' | detected_level="{args.level}"'
    return logql


def _go_string(text: str) -> str:
    """Escape for a double-quoted LogQL string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _ns(ts: datetime) -> int:
    return int(ts.timestamp() * 1e9)
