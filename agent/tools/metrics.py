"""Metrics tools: query_metrics (any PromQL) and get_service_health (a fixed checkup)."""

import asyncio
import math
from datetime import timedelta

from pydantic import BaseModel, Field

from agent.tools import prometheus as prom
from agent.tools.base import (
    ServiceName,
    ToolContext,
    fmt_duration,
    fmt_num,
    labels_str,
)

MAX_SERIES = 10
TREND_POINTS = 8
NOISY_LABELS = ("__name__", "job", "instance", "application")


class QueryMetricsInput(BaseModel):
    promql: str = Field(
        description="A PromQL expression, e.g. histogram_quantile(0.99, sum by (service, le) "
        '(rate(http_server_requests_seconds_bucket{uri!~"/actuator.*"}[1m])))'
    )
    minutes_back: int = Field(default=15, ge=1, le=180, description="How far back to look.")


async def query_metrics(ctx: ToolContext, args: QueryMetricsInput) -> str:
    """Run a PromQL query over a time range and get a summary of each series
    (last, avg, min, max and a short trend), not the raw points.

    Every series has a `service` label (gateway-service, order-service, payment-service)
    and a `version` label. Useful metrics:
    - http_server_requests_seconds_count / _bucket{service, uri, method, status}: incoming
      requests. Always add uri!~"/actuator.*" to skip health checks.
    - http_client_requests_seconds_count / _bucket{service, client_name, status}: outgoing
      calls (client_name = the called host, e.g. payment-service).
    - hikaricp_connections_active / _pending / _max: DB pool of order-service.
    - tomcat_threads_busy_threads, tomcat_threads_config_max_threads
    - jvm_memory_used_bytes{area="heap"}, jvm_memory_max_bytes, process_cpu_usage
    - resilience4j_circuitbreaker_state{name, state} (1 = current state)
    - up{job="services"}: 1 if Prometheus can scrape the service, 0 if down.
    Use rate(x[1m]) on counters, and for latency
    histogram_quantile(q, sum by (le, ...) (rate(..._bucket[1m]))).
    """
    end = ctx.now()
    start = end - timedelta(minutes=args.minutes_back)
    step = max(15, args.minutes_back * 60 // 60)  # ~60 points whatever the range
    series = await prom.query_range(ctx, args.promql, start, end, step)

    summaries = []
    for s in series:
        values = [float(v) for _, v in s["values"]]
        finite = [v for v in values if math.isfinite(v)]
        if finite:
            summaries.append((s["metric"], finite))
    header = f"query: {args.promql}\nrange: last {args.minutes_back}m, step {step}s"
    if not summaries:
        return (
            f"{header}\nNo data. Check the metric name and labels; the query is valid "
            "but matched nothing (or only NaN, e.g. a quantile over zero requests)."
        )

    summaries.sort(key=lambda item: item[1][-1], reverse=True)  # biggest current value first
    capped = len(summaries) > MAX_SERIES
    lines = [
        f"{header}, {len(summaries)} series"
        + (f" (showing top {MAX_SERIES} by last value)" if capped else "")
    ]
    for labels, values in summaries[:MAX_SERIES]:
        idx = [round(i * (len(values) - 1) / (TREND_POINTS - 1)) for i in range(TREND_POINTS)]
        trend = " ".join(fmt_num(values[i]) for i in sorted(set(idx)))
        lines.append(
            f"- {labels_str(labels, NOISY_LABELS)} last={fmt_num(values[-1])} "
            f"avg={fmt_num(sum(values) / len(values))} min={fmt_num(min(values))} "
            f"max={fmt_num(max(values))} | trend oldest->newest: {trend}"
        )
    return "\n".join(lines)


class ServiceHealthInput(BaseModel):
    service: ServiceName


async def get_service_health(ctx: ToolContext, args: ServiceHealthInput) -> str:
    """Quick health check of one service over the last 2 minutes: up/down, running
    version and uptime (a small uptime means it restarted), request rate, 5xx error
    rate, p99 latency, latency of its outgoing calls per dependency, circuit breaker
    states, (order-service) DB connection pool, and resources: heap used, CPU usage,
    time spent in GC pauses. A good first call for each service.
    """
    s = args.service
    sel = f'service="{s}", uri!~"/actuator.*"'
    queries = {
        "up": f'up{{job="services", service="{s}"}}',
        "uptime": f'last_over_time(process_uptime_seconds{{service="{s}"}}[15m])',
        "rps": f"sum(rate(http_server_requests_seconds_count{{{sel}}}[2m]))",
        "err": f'sum(rate(http_server_requests_seconds_count{{{sel}, status=~"5.."}}[2m]))'
        f" / sum(rate(http_server_requests_seconds_count{{{sel}}}[2m]))",
        "p99": "histogram_quantile(0.99, sum by (le) "
        f"(rate(http_server_requests_seconds_bucket{{{sel}}}[2m])))",
        "out_p99": "histogram_quantile(0.99, sum by (le, client_name) "
        f'(rate(http_client_requests_seconds_bucket{{service="{s}"}}[2m])))',
        "out_err": "sum by (client_name) (rate(http_client_requests_seconds_count"
        f'{{service="{s}", outcome!="SUCCESS"}}[2m]))',
        "breakers": f'resilience4j_circuitbreaker_state{{service="{s}"}} == 1',
        "pool": f'{{__name__=~"hikaricp_connections_(active|pending|max)", service="{s}"}}',
        "heap": f'sum(jvm_memory_used_bytes{{service="{s}", area="heap"}})'
        f' / sum(jvm_memory_max_bytes{{service="{s}", area="heap"}} > 0)',
        "cpu": f'max(process_cpu_usage{{service="{s}"}})',
        "gc": f'sum(rate(jvm_gc_pause_seconds_sum{{service="{s}"}}[2m]))',
    }
    results = dict(
        zip(
            queries,
            await asyncio.gather(*(prom.query(ctx, q) for q in queries.values())),
            strict=True,
        )
    )

    def one(key: str) -> float | None:
        r = results[key]
        if not r:
            return None
        v = prom.value_of(r[0])
        return v if math.isfinite(v) else None

    up = one("up")
    lines = []
    if up == 1:
        lines.append(f"{s}: UP")
    elif up == 0:
        lines.append(f"{s}: DOWN (Prometheus cannot scrape it: up=0)")
    else:
        lines.append(f"{s}: UNKNOWN (no 'up' series; Prometheus may not know this target)")

    if results["uptime"]:
        sample = results["uptime"][0]
        uptime = prom.value_of(sample)
        lines.append(
            f"version {sample['metric'].get('version', '?')}, "
            f"uptime {fmt_duration(uptime) if uptime < 60 else f'{uptime / 60:.0f}m'}"
            + (" (last known)" if up != 1 else "")
        )
    rps, err, p99 = one("rps"), one("err"), one("p99")
    lines.append(
        "last 2m: "
        + (f"{fmt_num(rps)} req/s" if rps is not None else "no requests")
        + (f", 5xx {err:.1%}" if err is not None else "")
        + (f", p99 {fmt_duration(p99)}" if p99 is not None else "")
    )
    outgoing = []
    out_err = {r["metric"].get("client_name"): prom.value_of(r) for r in results["out_err"]}
    for r in results["out_p99"]:
        v = prom.value_of(r)
        if math.isfinite(v):
            host = r["metric"].get("client_name", "?")
            failing = out_err.get(host, 0)
            outgoing.append(
                f"{host} p99 {fmt_duration(v)}"
                + (f" ({fmt_num(failing)} failed calls/s)" if failing else "")
            )
    if outgoing:
        lines.append("outgoing calls: " + "; ".join(outgoing))
    if results["breakers"]:
        lines.append(
            "circuit breakers: "
            + ", ".join(
                f"{r['metric'].get('name')}={r['metric'].get('state', '?').upper()}"
                for r in results["breakers"]
            )
        )
    if results["pool"]:
        pool = {
            r["metric"]["__name__"].rsplit("_", 1)[-1]: prom.value_of(r) for r in results["pool"]
        }
        lines.append(
            f"db pool: active {pool.get('active', 0):.0f} / max {pool.get('max', 0):.0f},"
            f" pending (waiting for a connection) {pool.get('pending', 0):.0f}"
        )
    heap, cpu, gc = one("heap"), one("cpu"), one("gc")
    if up == 1 and None not in (heap, cpu, gc):
        # cpu: share of the CPUs the container may use; gc: share of time paused for GC
        lines.append(f"resources: heap {heap:.0%} used, CPU {cpu:.0%}, GC pauses {gc:.1%} of time")
    return "\n".join(lines)
