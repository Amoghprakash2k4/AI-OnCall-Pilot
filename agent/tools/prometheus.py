"""Small Prometheus HTTP API client used by the metrics tools."""

from datetime import datetime
from typing import Any

import httpx

from agent.tools.base import ToolContext, ToolError


async def _get(ctx: ToolContext, path: str, params: dict[str, Any]) -> list[dict]:
    url = str(ctx.settings.prometheus_url).rstrip("/") + path
    try:
        resp = await ctx.http.get(url, params=params)
    except httpx.TimeoutException as e:
        raise ToolError(f"Prometheus did not answer in time ({url})") from e
    except httpx.HTTPError as e:
        raise ToolError(f"Could not reach Prometheus at {url}: {e}") from e
    try:
        body = resp.json()
    except ValueError as e:
        raise ToolError(f"Prometheus returned HTTP {resp.status_code}, not JSON") from e
    if body.get("status") != "success":
        # e.g. a PromQL parse error: the model can read this and fix its query
        raise ToolError(f"Prometheus error: {body.get('error', resp.text[:300])}")
    return body["data"]["result"]


async def query(ctx: ToolContext, promql: str) -> list[dict]:
    """Instant query: [{"metric": {...labels}, "value": [ts, "1.5"]}, ...]"""
    return await _get(ctx, "/api/v1/query", {"query": promql})


async def query_range(
    ctx: ToolContext, promql: str, start: datetime, end: datetime, step_seconds: int
) -> list[dict]:
    """Range query: [{"metric": {...}, "values": [[ts, "1.5"], ...]}, ...]"""
    return await _get(
        ctx,
        "/api/v1/query_range",
        {"query": promql, "start": start.timestamp(), "end": end.timestamp(), "step": step_seconds},
    )


def value_of(sample: dict) -> float:
    return float(sample["value"][1])
