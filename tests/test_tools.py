"""Each tool against a fake HTTP backend (httpx.MockTransport): no Docker needed."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from agent.config import Settings
from agent.tools import ToolContext, ToolError
from agent.tools.deploys import RecentDeploysInput, get_recent_deploys
from agent.tools.logs import SearchLogsInput, search_logs
from agent.tools.metrics import (
    QueryMetricsInput,
    ServiceHealthInput,
    get_service_health,
    query_metrics,
)
from agent.tools.traces import SlowTracesInput, get_slow_traces

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)


def ctx_with(handler, **settings) -> ToolContext:
    return ToolContext(
        Settings(_env_file=None, **settings),
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        now=lambda: NOW,
    )


def prom_ok(result: list) -> httpx.Response:
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


# ---------------------------------------------------------------- query_metrics


async def test_query_metrics_summarizes_series() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return prom_ok(
            [
                {
                    "metric": {"__name__": "x", "job": "services", "service": "a"},
                    "values": [[0, "1"], [15, "2"], [30, "NaN"], [45, "3"]],
                },
                {"metric": {"service": "b"}, "values": [[0, "10"], [15, "20"]]},
            ]
        )

    out = await query_metrics(ctx_with(handler), QueryMetricsInput(promql="x", minutes_back=15))
    assert seen["query"] == "x" and seen["step"] == "15"
    lines = out.splitlines()
    assert lines[2].startswith('- {service="b"} last=20')  # biggest last value first
    assert 'service="a"} last=3 avg=2 min=1 max=3' in lines[3]  # NaN skipped
    assert "job" not in out and "__name__" not in out


async def test_query_metrics_reports_promql_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"status": "error", "error": "parse error: unclosed ("})

    with pytest.raises(ToolError, match="unclosed"):
        await query_metrics(ctx_with(handler), QueryMetricsInput(promql="rate(x[1m]"))


async def test_query_metrics_no_data() -> None:
    out = await query_metrics(ctx_with(lambda r: prom_ok([])), QueryMetricsInput(promql="x"))
    assert "No data" in out


# ---------------------------------------------------------------- get_service_health


async def test_service_health_down_service() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params["query"]
        if q.startswith("up"):
            return prom_ok([{"metric": {}, "value": [0, "0"]}])
        if "process_uptime" in q:
            return prom_ok([{"metric": {"version": "1.2.0"}, "value": [0, "3600"]}])
        return prom_ok([])

    out = await get_service_health(ctx_with(handler), ServiceHealthInput(service="payment-service"))
    assert "DOWN" in out
    assert "version 1.2.0" in out and "(last known)" in out
    assert "no requests" in out


async def test_service_health_healthy_with_dependencies() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params["query"]
        table = {
            "up{": [{"metric": {}, "value": [0, "1"]}],
            "last_over_time": [{"metric": {"version": "1.0.0"}, "value": [0, "30"]}],
            "client_name)": [{"metric": {"client_name": "payment-service"}, "value": [0, "2.5"]}],
            "resilience4j": [
                {"metric": {"name": "payment-service", "state": "open"}, "value": [0, "1"]}
            ],
            "hikaricp": [
                {"metric": {"__name__": "hikaricp_connections_pending"}, "value": [0, "7"]}
            ],
            "jvm_memory": [{"metric": {}, "value": [0, "0.97"]}],
            "jvm_gc": [{"metric": {}, "value": [0, "0.31"]}],
        }
        for needle, result in table.items():
            if needle in q:
                return prom_ok(result)
        return prom_ok([{"metric": {}, "value": [0, "0.5"]}])

    out = await get_service_health(ctx_with(handler), ServiceHealthInput(service="order-service"))
    assert "order-service: UP" in out
    assert "uptime 30.00s" in out  # recently restarted
    assert "payment-service p99 2.50s" in out
    assert "payment-service=OPEN" in out
    assert "pending (waiting for a connection) 7" in out
    assert "heap 97% used, CPU 50%, GC pauses 31.0% of time" in out


# ---------------------------------------------------------------- search_logs


def loki_line(ts: datetime, line: str, level: str = "error", trace: str = "t1") -> dict:
    return {
        "stream": {"service_name": "order-service", "detected_level": level, "trace_id": trace},
        "values": [[str(int(ts.timestamp() * 1e9)), line]],
    }


async def test_search_logs_groups_repeated_messages() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        t = NOW - timedelta(minutes=1)
        result = [
            loki_line(
                t + timedelta(seconds=i), f"orderId={i} timed out after {900 + i}ms", trace=f"tr{i}"
            )
            for i in range(5)
        ]
        result.append(loki_line(t, "Hikari pool exhausted"))
        return httpx.Response(200, json={"data": {"result": result}})

    out = await search_logs(
        ctx_with(handler), SearchLogsInput(service="order-service", query='a.b "x"', level="error")
    )
    assert seen["query"] == (
        '{service_name="order-service"} |~ "(?i)a\\\\.b \\"x\\"" | detected_level="error"'
    )
    lines = out.splitlines()
    assert "6 lines" in lines[0] and "2 distinct messages" in lines[0]
    assert lines[1].startswith("- 5x 08:59:00Z-08:59:04Z ERROR orderId=4")  # latest example
    assert "trace=tr4" in lines[1]
    assert "1x" in lines[2]


async def test_search_logs_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"result": []}})

    out = await search_logs(ctx_with(handler), SearchLogsInput(service="payment-service"))
    assert out.startswith("No log lines")


# ---------------------------------------------------------------- get_slow_traces


def span(
    trace: str,
    sid: str,
    parent: str,
    name: str,
    start_ms: int,
    end_ms: int,
    kind: int = 2,
    error: str | None = None,
    peer: str | None = None,
) -> dict:
    base = 1_797_000_000_000_000_000
    s = {
        "traceId": trace,
        "spanId": sid,
        "name": name,
        "kind": kind,
        "startTimeUnixNano": str(base + start_ms * 1_000_000),
        "endTimeUnixNano": str(base + end_ms * 1_000_000),
        "status": {},
        "attributes": [],
    }
    if parent:
        s["parentSpanId"] = parent
    if peer:
        s["attributes"].append({"key": "server.address", "value": {"stringValue": peer}})
    if error:
        s["status"] = {"code": 2}
        s["events"] = [
            {
                "name": "exception",
                "attributes": [
                    {
                        "key": "exception.type",
                        "value": {"stringValue": "java.net.SocketTimeoutException"},
                    },
                    {"key": "exception.message", "value": {"stringValue": error}},
                ],
            }
        ]
    return s


def resource(service: str, spans: list[dict]) -> dict:
    return {
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
        "scopeSpans": [{"spans": spans}],
    }


def jaeger_body() -> dict:
    # trace A: slow, the time is inside payment-service; order's client span errors
    # trace B: fast and healthy; trace C: a health check that must be ignored
    return {
        "result": {
            "resourceSpans": [
                resource(
                    "gateway-service",
                    [
                        span("A", "g1", "", "POST /api/orders", 0, 2100),
                        span("A", "g2", "g1", "POST", 5, 2095, kind=3, peer="order-service"),
                        span("B", "h1", "", "POST /api/orders", 0, 60),
                        span("C", "x1", "", "GET /actuator/prometheus", 0, 5000),
                    ],
                ),
                resource(
                    "order-service",
                    [
                        span("A", "o1", "g2", "POST /orders", 10, 2090),
                        span(
                            "A",
                            "o2",
                            "o1",
                            "POST",
                            20,
                            2080,
                            kind=3,
                            peer="payment-service",
                            error="Read timed out",
                        ),
                    ],
                ),
                resource("payment-service", [span("A", "p1", "o2", "POST /charge", 25, 2075)]),
            ]
        }
    }


async def test_slow_traces_find_where_time_goes_and_errors() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return httpx.Response(200, json=jaeger_body())

    out = await get_slow_traces(
        ctx_with(handler), SlowTracesInput(service="gateway-service", limit=1)
    )
    assert request_path_ok(seen)
    assert "Examined 2 traces" in out  # the actuator trace is skipped
    assert "1 contain errors" in out
    assert "1. trace A gateway-service 'POST /api/orders' 2.10s, 5 spans, 1 error spans" in out
    most = next(line for line in out.splitlines() if "most self-time" in line)
    assert most.split(": ", 1)[1].startswith("payment-service 'POST /charge' 2.05s")
    assert (
        "error: order-service 'POST' -> payment-service: "
        "java.net.SocketTimeoutException: Read timed out"
    ) in out


def request_path_ok(params: dict) -> bool:
    return params["query.service_name"] == "gateway-service" and params[
        "query.start_time_min"
    ].endswith("Z")


async def test_slow_traces_none() -> None:
    out = await get_slow_traces(
        ctx_with(lambda r: httpx.Response(404, text="not found")),
        SlowTracesInput(service="payment-service"),
    )
    assert out.startswith("No traces")


# ---------------------------------------------------------------- get_recent_deploys


async def test_recent_deploys(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    rows = [
        {
            "timestamp": (NOW - timedelta(hours=5)).isoformat(),
            "service": "order-service",
            "version": "1.0.1",
            "previous_version": "1.0.0",
            "changed_config": {},
        },
        {
            "timestamp": (NOW - timedelta(minutes=8)).isoformat(),
            "service": "payment-service",
            "version": "1.1.0",
            "previous_version": "1.0.0",
            "changed_config": {"PAYMENT_DELAY_MS": "3000"},
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    ctx = ctx_with(lambda r: httpx.Response(500), deploy_history_path=path)

    out = await get_recent_deploys(ctx, RecentDeploysInput(minutes_back=60))
    assert out.splitlines()[0].startswith("1 deploys")
    assert (
        "08:52:00Z (8m ago) payment-service 1.0.0 -> 1.1.0; config changed: PAYMENT_DELAY_MS=3000"
    ) in out

    none = await get_recent_deploys(ctx, RecentDeploysInput(minutes_back=5))
    assert "No deploys" in none and "latest deploy was 8m ago" in none


async def test_recent_deploys_missing_file(tmp_path: Path) -> None:
    ctx = ctx_with(lambda r: httpx.Response(500), deploy_history_path=tmp_path / "none.jsonl")
    out = await get_recent_deploys(ctx, RecentDeploysInput())
    assert "does not exist" in out
