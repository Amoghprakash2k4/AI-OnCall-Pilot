"""Carry out scenario actions against the running demo system, and wait for its state.

Everything here talks to the real stack (HTTP, docker compose, Prometheus). It is
used by faults/inject.py (manual) and eval/run.py (the evaluation).
"""

import asyncio
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from faults.scenario import (
    Action,
    CommandAction,
    DeployAction,
    DockerAction,
    HttpAction,
    WaitAction,
)

COMPOSE = ["docker", "compose", "-f", "infra/docker-compose.yml"]
SERVICE_PORTS = {"gateway-service": 8090, "order-service": 8091, "payment-service": 8092}


class FaultError(RuntimeError):
    """An action failed or the system never reached the expected state."""


def _run(cmd: list[str], timeout: float = 180) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise FaultError(f"{' '.join(cmd)} failed:\n{result.stdout}{result.stderr}")


async def wait_until_healthy(http: httpx.AsyncClient, service: str, timeout: float = 180) -> None:
    """Poll /actuator/health until UP: a restarted Spring Boot service needs ~20-40 s."""
    url = f"http://localhost:{SERVICE_PORTS[service]}/actuator/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if (await http.get(url, timeout=3)).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(2)
    raise FaultError(f"{service} not healthy after {timeout:.0f}s ({url})")


async def run_action(action: Action, http: httpx.AsyncClient, history: Path) -> None:
    """Perform one action. Deploys are recorded in `history` (the eval keeps one deploy
    log per scenario, so one scenario's deploys don't show up in the next one)."""
    match action:
        case HttpAction():
            resp = await http.request(action.method, action.url, json=action.json_body, timeout=10)
            if resp.status_code >= 400:
                raise FaultError(f"{action.method} {action.url} -> {resp.status_code} {resp.text}")
        case DeployAction():
            cmd = [sys.executable, "-m", "scripts.deploy", action.service, action.version]
            cmd += [f"{k}={v}" for k, v in action.config.items()]
            cmd += ["--history", str(history)] + (["--reset"] if action.reset else [])
            await asyncio.to_thread(_run, cmd)
            await wait_until_healthy(http, action.service)
        case DockerAction():
            await asyncio.to_thread(_run, [*COMPOSE, action.command, action.service])
            if action.command == "start":
                await wait_until_healthy(http, action.service)
        case CommandAction():
            await asyncio.to_thread(_run, action.args)
        case WaitAction():
            await asyncio.sleep(action.seconds)


async def run_actions(actions: list[Action], http: httpx.AsyncClient, history: Path) -> None:
    for action in actions:
        await run_action(action, http, history)


async def active_alerts(http: httpx.AsyncClient, prometheus_url: str) -> list[dict]:
    resp = await http.get(prometheus_url.rstrip("/") + "/api/v1/alerts", timeout=10)
    resp.raise_for_status()
    return resp.json()["data"]["alerts"]


async def wait_for_alert(
    http: httpx.AsyncClient,
    prometheus_url: str,
    name: str,
    service: str,
    timeout: float,
    on_tick: Callable[[float], None] | None = None,
) -> dict:
    """Poll Prometheus until the alert is FIRING; return it. FaultError on timeout."""
    start = time.monotonic()
    while (elapsed := time.monotonic() - start) < timeout:
        for a in await active_alerts(http, prometheus_url):
            labels = a["labels"]
            if (labels.get("alertname"), labels.get("service"), a["state"]) == (
                name,
                service,
                "firing",
            ):
                return a
        if on_tick:
            on_tick(elapsed)
        await asyncio.sleep(5)
    raise FaultError(f"{name} on {service} did not fire within {timeout:.0f}s")


async def wait_for_quiet(
    http: httpx.AsyncClient, prometheus_url: str, timeout: float = 300, settle: float = 30
) -> None:
    """Wait until no alert is pending or firing, then `settle` more seconds, so the
    next scenario starts from a healthy system."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alerts = await active_alerts(http, prometheus_url)
        if not alerts:
            await asyncio.sleep(settle)
            return
        await asyncio.sleep(5)
    names = ", ".join(
        f"{a['labels'].get('alertname')}[{a['labels'].get('service')}]" for a in alerts
    )
    raise FaultError(f"alerts still active after {timeout:.0f}s: {names}")
