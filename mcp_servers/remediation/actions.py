"""How each allowed action is actually carried out on the demo system (docker compose +
scripts/deploy.py). Kept apart from the checks in guard.py, so tests can swap it out."""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

COMPOSE = ["docker", "compose", "-f", "infra/docker-compose.yml"]
SERVICE_PORTS = {"gateway-service": 8090, "order-service": 8091, "payment-service": 8092}


class ActionError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: float = 180) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise ActionError(f"{' '.join(cmd[:6])} failed: {(result.stderr or result.stdout)[-500:]}")
    return result.stdout


async def wait_until_healthy(service: str, timeout: float = 180) -> float:
    """Poll /actuator/health until UP. Returns the seconds it took."""
    url = f"http://localhost:{SERVICE_PORTS[service]}/actuator/health"
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=3) as http:
        while time.monotonic() - start < timeout:
            try:
                if (await http.get(url)).status_code == 200:
                    return time.monotonic() - start
            except httpx.HTTPError:
                pass
            await asyncio.sleep(2)
    raise ActionError(f"{service} not healthy {timeout:.0f}s after the action")


def rollback_plan(history: list[dict], service: str) -> tuple[str, dict[str, str], str]:
    """Undo the service's most recent deploy: go back to the state before it.

    Returns (version, config, description). If an earlier deploy of the service exists,
    restore its version and config; otherwise restore the defaults with the version the
    last deploy replaced."""
    deploys = [h for h in history if h.get("service") == service]
    if not deploys:
        raise ActionError(f"no deploy of {service} in the history: nothing to roll back")
    last = deploys[-1]
    if len(deploys) >= 2:
        before = deploys[-2]
        return (
            before["version"],
            dict(before.get("config", {})),
            (f"back to the deploy of {before['timestamp']} (version {before['version']})"),
        )
    return (
        last["previous_version"],
        {},
        (f"back to version {last['previous_version']} with default config"),
    )


def read_history(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def restart_service(service: str) -> str:
    await asyncio.to_thread(_run, [*COMPOSE, "restart", service])
    took = await wait_until_healthy(service)
    return f"Restarted {service}; healthy again after {took:.0f}s."


async def rollback_deploy(service: str, history_path: Path) -> str:
    version, config, description = rollback_plan(read_history(history_path), service)
    cmd = [
        sys.executable,
        "-m",
        "scripts.deploy",
        service,
        version,
        "--reset",
        "--history",
        str(history_path),
    ]
    cmd += [f"{k}={v}" for k, v in config.items()]
    await asyncio.to_thread(_run, cmd)
    took = await wait_until_healthy(service)
    return f"Rolled back {service} {description}; healthy again after {took:.0f}s."
