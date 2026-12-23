"""Start the live demo: one entry point, like a Spring Boot MainApplication.

    python3 main.py           start everything and open http://127.0.0.1:8000
    python3 main.py --stop    stop the stack (the Docker containers)

What it does, in order:
    1. switches to the project's Python 3.12 environment (via uv) if needed
    2. starts Docker Desktop if it isn't running
    3. starts the stack: 3 Spring Boot services, Postgres, Prometheus, Loki, Jaeger,
       Grafana and the load generator (docker compose up -d --build)
    4. waits until the 3 services answer /actuator/health
    5. starts the demo web server (demo/server.py) and opens the browser

Ctrl+C stops the web server; the stack keeps running until `python3 main.py --stop`.
Needs GEMINI_API_KEY in .env (the agent's LLM). Live runs are guarded by an access code;
on your own machine any value works, so it defaults to "local".
"""

import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COMPOSE = ["docker", "compose", "-f", str(ROOT / "infra" / "docker-compose.yml")]
SERVICES = {"gateway-service": 8090, "order-service": 8091, "payment-service": 8092}
CODE = os.environ.get("DEMO_ACCESS_CODE") or "local"
URL = f"http://127.0.0.1:8000/?code={CODE}"


def step(text: str) -> None:
    print(f"\n==> {text}", flush=True)


def ensure_project_python() -> None:
    """Re-run this file inside the project's .venv (Python 3.12 + dependencies), so plain
    `python3 main.py` works whatever Python the shell has."""
    if Path(sys.prefix).resolve() == (ROOT / ".venv").resolve():
        return
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    if not Path(uv).exists():
        sys.exit("uv is not installed: https://docs.astral.sh/uv/ (or `brew install uv`)")
    os.chdir(ROOT)
    os.execv(uv, [uv, "run", "--python", "3.12", "python", __file__, *sys.argv[1:]])


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, cwd=ROOT, check=True)


def docker_running() -> bool:
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def start_docker() -> None:
    if docker_running():
        return
    step("Starting Docker Desktop")
    subprocess.run(["open", "-a", "Docker"], check=True)
    deadline = time.monotonic() + 180
    while not docker_running():
        if time.monotonic() > deadline:
            sys.exit("Docker Desktop did not start within 3 minutes. Open it by hand and retry.")
        time.sleep(3)


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/actuator/health", timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def wait_for_services(timeout: float = 300) -> None:
    step("Waiting for the services to be healthy (about 30-60 s)")
    deadline = time.monotonic() + timeout
    for name, port in SERVICES.items():
        while not healthy(port):
            if time.monotonic() > deadline:
                sys.exit(f"{name} is not healthy after {timeout:.0f} s. See: make logs S={name}")
            time.sleep(2)
        print(f"    {name} is up (:{port})", flush=True)


def keep_mac_awake() -> None:
    """A sleeping Mac freezes the stack mid-run. caffeinate -w <pid> holds the Mac awake
    for as long as this process lives, then exits by itself."""
    if shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])


def main() -> None:
    ensure_project_python()
    if "--stop" in sys.argv:
        step("Stopping the stack")
        run([*COMPOSE, "down"])
        return
    if not (ROOT / ".env").exists():
        sys.exit("No .env file: copy .env.example to .env and set GEMINI_API_KEY.")

    start_docker()
    step("Starting the stack (the first build takes a few minutes)")
    run([*COMPOSE, "up", "-d", "--build"])
    wait_for_services()

    step(f"Starting the demo console: {URL}")
    print("    Ctrl+C stops it. `python3 main.py --stop` stops the stack.", flush=True)
    os.environ["DEMO_ACCESS_CODE"] = CODE  # read by demo.settings when the server starts
    keep_mac_awake()
    threading.Timer(4, webbrowser.open, args=[URL]).start()

    from demo.server import main as serve  # imported here: needs the project environment

    serve()


if __name__ == "__main__":
    main()
