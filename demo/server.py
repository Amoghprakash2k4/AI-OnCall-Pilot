"""The demo's web server (aiohttp, already a dependency through the MCP SDK and Slack).

    GET  /                       the page (demo/static/index.html)
    GET  /api/info               scenarios, whether live runs are possible, runs left today
    GET  /api/events             Server-Sent Events of the current live run (see hub.py)
    POST /api/runs               start a live run: {"scenario": id, "code": access code}
    POST /api/decision           approve/reject: {"token": from /api/runs, "approve": bool}
    GET  /api/health             each service's up/error rate/p99/heap + active alerts
    GET  /api/recordings/{id}    a recorded run's events, for replay

The server listens on 127.0.0.1 only. On the demo VM, Caddy terminates HTTPS and
forwards to it (deploy/Caddyfile); Prometheus, Grafana and the services are never exposed.
"""

import asyncio
import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from aiohttp import web

from agent.config import Settings, get_settings
from agent.llm.factory import create_llm_client
from demo import recordings
from demo.hub import Hub
from demo.limits import Usage, code_matches, visitor_key
from demo.live import Busy, LiveDemo, scenario_info
from demo.settings import DemoSettings

log = logging.getLogger("demo")
STATIC = Path(__file__).parent / "static"
HEALTH_CACHE_SECONDS = 4  # many open tabs poll /api/health; Prometheus sees one query per 4 s

SERVICES = ["gateway-service", "order-service", "payment-service"]
REQUESTS = 'http_server_requests_seconds_count{job="services", uri!~"/actuator.*"'
HEALTH_QUERIES = {  # the same expressions as the alert rules in infra/prometheus/alerts.yml
    "up": 'up{job="services"}',
    "error_rate": f"sum by (service) (rate({REQUESTS}, status=~'5..'}}[1m])) / "
    f"sum by (service) (rate({REQUESTS}}}[1m]))",
    "p99_seconds": "histogram_quantile(0.99, sum by (service, le) (rate("
    'http_server_requests_seconds_bucket{job="services", uri!~"/actuator.*"}[1m])))',
    "heap": 'sum by (service) (jvm_memory_used_bytes{job="services", area="heap"}) / '
    'sum by (service) (jvm_memory_max_bytes{job="services", area="heap"} > 0)',
}

# Keys of the aiohttp app (typed, so a typo is an error, not a silent None).
DEMO = web.AppKey("demo", DemoSettings)
SETTINGS = web.AppKey("settings", Settings)
HUB = web.AppKey("hub", Hub)
LIVE = web.AppKey("live", LiveDemo)
USAGE = web.AppKey("usage", Usage)
HTTP = web.AppKey("http", httpx.AsyncClient)
HEALTH_CACHE = web.AppKey("health_cache", dict)


def visitor_ip(request: web.Request, trust_proxy: bool) -> str:
    """The visitor's address. Behind Caddy every request comes from 127.0.0.1, and the
    real address is the first entry of X-Forwarded-For (Caddy sets it)."""
    forwarded = request.headers.get("X-Forwarded-For", "")
    if trust_proxy and request.remote in ("127.0.0.1", "::1") and forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote or "unknown"


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def info(request: web.Request) -> web.Response:
    demo, live = request.app[DEMO], request.app[LIVE]
    available = {p.stem for p in demo.recordings_dir.glob("*.json")}
    return web.json_response(
        {
            "scenarios": [
                {**scenario_info(s), "has_recording": s.id in available}
                for s in live.scenarios.values()
            ],
            "live_enabled": demo.live_enabled,
            "runs_left_today": request.app[USAGE].runs_left() if demo.live_enabled else 0,
            "busy": live.busy,
            "current": live.scenario.id if live.busy and live.scenario else None,
            "viewers": request.app[HUB].viewers,
            "model": live.llm.model,
        }
    )


async def start_run(request: web.Request) -> web.Response:
    demo, live, usage = request.app[DEMO], request.app[LIVE], request.app[USAGE]
    body = await _json(request)
    if not demo.live_enabled:
        return _error(403, "Live runs are switched off on this server. Watch a replay.")
    if not code_matches(body.get("code"), demo.access_code.get_secret_value()):
        return _error(403, "This link has no valid access code, so you can watch replays only.")
    scenario = body.get("scenario")
    if scenario not in live.scenarios:
        return _error(400, f"Unknown scenario {scenario!r}.")
    if live.busy:
        return _error(409, "A live run is already in progress. It's shown below: watch it.")
    visitor = visitor_key(visitor_ip(request, demo.trust_proxy))
    if why := usage.refusal(visitor):
        return _error(429, why)
    if not await live.system_quiet():
        return _error(409, "The system is still recovering from the last run. Try in a minute.")
    try:
        token = live.start(scenario)  # re-checks busy: two clicks may both get this far
    except Busy as e:
        return _error(409, str(e))
    usage.record(visitor)
    live.task.add_done_callback(lambda _: usage.finished())
    return web.json_response({"token": token})


async def decision(request: web.Request) -> web.Response:
    body = await _json(request)
    try:
        approval = request.app[LIVE].decide(body.get("token"), bool(body.get("approve")))
    except PermissionError as e:
        return _error(403, str(e))
    except (ValueError, KeyError) as e:  # already decided, expired, nothing pending
        return _error(409, str(e))
    return web.json_response({"status": approval.status})


async def events(request: web.Request) -> web.StreamResponse:
    """Server-Sent Events. A comment line every 15 s keeps proxies from closing it."""
    resp = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        }
    )
    await resp.prepare(request)
    stream = request.app[HUB].subscribe()
    next_event = asyncio.ensure_future(anext(stream))
    try:
        while True:
            done, _ = await asyncio.wait({next_event}, timeout=15)
            if not done:
                await resp.write(b": keep-alive\n\n")
                continue
            event = next_event.result()
            await resp.write(f"data: {json.dumps(event)}\n\n".encode())
            next_event = asyncio.ensure_future(anext(stream))
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        next_event.cancel()
        await stream.aclose()
    return resp


async def health(request: web.Request) -> web.Response:
    cache = request.app[HEALTH_CACHE]
    if time.monotonic() - cache.get("at", 0) > HEALTH_CACHE_SECONDS:
        cache["data"] = await _query_health(request.app[HTTP], request.app[SETTINGS])
        cache["at"] = time.monotonic()
    return web.json_response(cache["data"])


async def _query_health(http: httpx.AsyncClient, settings: Settings) -> dict[str, Any]:
    base = str(settings.prometheus_url).rstrip("/")
    services: dict[str, dict[str, float | None]] = {
        s: dict.fromkeys(HEALTH_QUERIES) for s in SERVICES
    }
    try:
        for key, query in HEALTH_QUERIES.items():
            resp = await http.get(f"{base}/api/v1/query", params={"query": query}, timeout=5)
            resp.raise_for_status()
            for series in resp.json()["data"]["result"]:
                service = series["metric"].get("service")
                value = float(series["value"][1])
                if service in services:
                    services[service][key] = None if value != value else value  # NaN -> None
        resp = await http.get(f"{base}/api/v1/alerts", timeout=5)
        resp.raise_for_status()
        alerts = [
            {
                "name": a["labels"].get("alertname"),
                "service": a["labels"].get("service"),
                "state": a["state"],
            }
            for a in resp.json()["data"]["alerts"]
        ]
    except (httpx.HTTPError, KeyError, ValueError) as e:
        return {"ok": False, "error": f"Prometheus unavailable: {type(e).__name__}"}
    return {"ok": True, "services": services, "alerts": alerts}


async def recording(request: web.Request) -> web.Response:
    scenario_id = request.match_info["scenario"]
    if scenario_id not in request.app[LIVE].scenarios:
        return _error(404, "No such scenario.")
    data = recordings.load(request.app[DEMO].recordings_dir, scenario_id)
    return web.json_response(data) if data else _error(404, "No recording for this scenario.")


async def _json(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


@web.middleware
async def security_headers(request: web.Request, handler) -> web.StreamResponse:
    resp = await handler(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")  # don't leak ?code= onwards
    resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


def create_app(
    demo: DemoSettings, settings: Settings, live: LiveDemo, http: httpx.AsyncClient
) -> web.Application:
    app = web.Application(middlewares=[security_headers], client_max_size=16 * 1024)
    app[DEMO], app[SETTINGS], app[LIVE], app[HUB], app[HTTP] = (
        demo,
        settings,
        live,
        live.hub,
        http,
    )
    app[USAGE] = Usage(
        demo.state_dir / "usage.json",
        demo.daily_runs,
        demo.runs_per_visitor,
        demo.cooldown_seconds,
    )
    app[HEALTH_CACHE] = {}
    app.router.add_get("/", index)
    app.router.add_get("/api/info", info)
    app.router.add_get("/api/events", events)
    app.router.add_post("/api/runs", start_run)
    app.router.add_post("/api/decision", decision)
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/recordings/{scenario}", recording)
    app.router.add_static("/static/", STATIC)
    return app


async def serve() -> None:
    demo, settings = DemoSettings(), get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        live = LiveDemo(demo, settings, create_llm_client(settings), http, Hub())
        await live.recover()
        runner = web.AppRunner(create_app(demo, settings, live, http))
        await runner.setup()
        await web.TCPSite(runner, demo.host, demo.port).start()
        state = "ON" if demo.live_enabled else "OFF (set DEMO_ACCESS_CODE)"
        log.info("demo on http://%s:%s  live runs: %s", demo.host, demo.port, state)
        try:
            await asyncio.Event().wait()  # run until stopped (Ctrl-C / systemd)
        finally:
            await runner.cleanup()


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):  # Ctrl-C is the normal way to stop
        asyncio.run(serve())
