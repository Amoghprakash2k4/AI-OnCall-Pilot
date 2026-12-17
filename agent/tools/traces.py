"""get_slow_traces: find the slowest (or failing) requests in Jaeger and say where the
time went and which span failed.

Uses Jaeger's /api/v3 query API (the older /api/traces was removed in Jaeger 2.23).
Spans come back in OTLP JSON: result.resourceSpans[].scopeSpans[].spans[].
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, timedelta

import httpx
from pydantic import BaseModel, Field

from agent.tools.base import ServiceName, ToolContext, ToolError, fmt_duration, truncate

SEARCH_DEPTH = 100  # traces fetched per call


class SlowTracesInput(BaseModel):
    service: ServiceName
    minutes_back: int = Field(default=15, ge=1, le=60)
    limit: int = Field(default=5, ge=1, le=10, description="How many traces to describe.")
    only_errors: bool = Field(default=False, description="Only traces containing an error span.")


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    service: str
    name: str
    start_ns: int
    end_ns: int
    error: str | None  # why it failed, if it did
    peer: str | None  # called host, for client spans
    children: list["Span"] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return (self.end_ns - self.start_ns) / 1e9

    @property
    def self_time(self) -> float:
        """Time spent in this span itself, not waiting for its children."""
        return max(0.0, self.duration - sum(c.duration for c in self.children))

    @property
    def label(self) -> str:
        target = f" -> {self.peer}" if self.peer else ""
        return f"{self.service} '{self.name}'{target}"


async def get_slow_traces(ctx: ToolContext, args: SlowTracesInput) -> str:
    """Look at recent request traces that involve a service and report the slowest
    ones: total duration, where the time was actually spent (spans with the most
    self-time, which points at the guilty service or DB query) and every error span
    with its exception. Also summarizes all examined traces (p50/p99, error count).
    This is the best tool for finding WHICH downstream service or query causes
    latency or errors seen at the alerting service.
    """
    traces = await _fetch(ctx, args)
    roots = []
    for spans in traces.values():
        root = _build_tree(spans)
        if root and "/actuator" not in root.name:  # skip health checks / scrapes
            roots.append((root, spans))
    if not roots:
        return (
            f"No traces involving {args.service} in the last {args.minutes_back}m "
            "(excluding health checks). Is the service receiving traffic?"
        )

    durations = sorted(r.duration for r, _ in roots)
    with_errors = [(r, s) for r, s in roots if any(sp.error for sp in s)]
    p = lambda q: durations[min(len(durations) - 1, int(q * len(durations)))]  # noqa: E731
    lines = [
        f"Examined {len(roots)} traces involving {args.service} in the last "
        f"{args.minutes_back}m: duration p50 {fmt_duration(p(0.5))}, p99 "
        f"{fmt_duration(p(0.99))}, max {fmt_duration(durations[-1])}; "
        f"{len(with_errors)} contain errors.",
    ]
    lines += _where_time_goes(roots)

    pool = with_errors if args.only_errors else roots
    pool = sorted(pool, key=lambda item: item[0].duration, reverse=True)[: args.limit]
    title = "errors" if args.only_errors else "slowest"
    lines.append(f"{len(pool)} {title} traces:")
    for i, (root, spans) in enumerate(pool, start=1):
        errors = [s for s in spans if s.error]
        lines.append(
            f"{i}. trace {root.trace_id} {root.label} {fmt_duration(root.duration)}, "
            f"{len(spans)} spans" + (f", {len(errors)} error spans" if errors else "")
        )
        top = sorted(spans, key=lambda s: s.self_time, reverse=True)[:3]
        lines.append(
            "   most self-time: " + "; ".join(f"{s.label} {fmt_duration(s.self_time)}" for s in top)
        )
        for s in errors[:3]:
            lines.append(f"   error: {s.label}: {truncate(s.error or '', 200)}")
    return "\n".join(lines)


def _where_time_goes(roots: list[tuple[Span, list[Span]]]) -> list[str]:
    """Across the slowest 20% of traces, which (service, span) holds the most self-time."""
    slow = sorted(roots, key=lambda item: item[0].duration, reverse=True)
    slow = slow[: max(1, len(slow) // 5)]
    totals: dict[str, float] = defaultdict(float)
    for _, spans in slow:
        for s in spans:
            totals[s.label] += s.self_time
    grand = sum(totals.values()) or 1.0
    top = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:3]
    return [
        f"In the slowest {len(slow)} traces, self-time is spent in: "
        + "; ".join(f"{label} {value / grand:.0%}" for label, value in top)
    ]


async def _fetch(ctx: ToolContext, args: SlowTracesInput) -> dict[str, list[Span]]:
    end = ctx.now()
    start = end - timedelta(minutes=args.minutes_back)
    url = str(ctx.settings.jaeger_url).rstrip("/") + "/api/v3/traces"
    params = {
        "query.service_name": args.service,
        "query.start_time_min": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "query.start_time_max": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "query.search_depth": SEARCH_DEPTH,
    }
    try:
        resp = await ctx.http.get(url, params=params)
    except httpx.HTTPError as e:
        raise ToolError(f"Could not reach Jaeger at {url}: {e}") from e
    if resp.status_code == 404:
        return {}  # Jaeger answers 404 when no trace matches
    if resp.status_code != 200:
        raise ToolError(f"Jaeger error {resp.status_code}: {resp.text[:300]}")
    return parse_otlp(resp.json())


def parse_otlp(body: dict) -> dict[str, list[Span]]:
    """OTLP JSON -> {trace_id: [Span, ...]}"""
    traces: dict[str, list[Span]] = defaultdict(list)
    for rs in body.get("result", {}).get("resourceSpans", []):
        service = _attr(rs.get("resource", {}).get("attributes", []), "service.name") or "?"
        for ss in rs.get("scopeSpans", []):
            for sp in ss.get("spans", []):
                attrs = sp.get("attributes", [])
                traces[sp["traceId"]].append(
                    Span(
                        trace_id=sp["traceId"],
                        span_id=sp["spanId"],
                        parent_id=sp.get("parentSpanId", ""),
                        service=service,
                        name=sp.get("name", "?"),
                        start_ns=int(sp["startTimeUnixNano"]),
                        end_ns=int(sp["endTimeUnixNano"]),
                        error=_error_of(sp, attrs),
                        peer=_attr(attrs, "server.address") if sp.get("kind") == 3 else None,
                    )
                )
    return traces


def _build_tree(spans: list[Span]) -> Span | None:
    by_id = {s.span_id: s for s in spans}
    root = None
    for s in spans:
        parent = by_id.get(s.parent_id)
        if parent:
            parent.children.append(s)
        elif root is None or s.start_ns < root.start_ns:
            root = s
    return root


def _attr(attrs: list[dict], key: str) -> str | None:
    for a in attrs:
        if a.get("key") == key:
            value = a.get("value", {})
            return str(next(iter(value.values()), "")) if value else None
    return None


def _error_of(span: dict, attrs: list[dict]) -> str | None:
    status = span.get("status") or {}
    status_code = _attr(attrs, "http.response.status_code")
    is_error = status.get("code") in (2, "STATUS_CODE_ERROR") or (
        status_code is not None and status_code.isdigit() and int(status_code) >= 500
    )
    if not is_error:
        return None
    for event in span.get("events", []):
        if event.get("name") == "exception":
            ev = event.get("attributes", [])
            return f"{_attr(ev, 'exception.type')}: {_attr(ev, 'exception.message')}"
    if status.get("message"):
        return status["message"]
    return f"HTTP {status_code}" if status_code else "error status"
