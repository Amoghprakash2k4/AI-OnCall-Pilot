"""Deploy a service: restart it with a new VERSION and config, and record it.

    scripts/deploy.sh order-service 1.1.0 DB_POOL_SIZE=2
    scripts/deploy.sh payment-service 1.0.1 PAYMENT_DELAY_MS=3000
    scripts/deploy.sh order-service 1.0.0 --reset        # back to defaults (rollback)

How it works:
1. Config overrides live in infra/runtime/<service>.env (git-ignored). docker compose
   loads infra/env/<service>.env (defaults) and then this file, so overrides win.
2. The service container is recreated so it starts with the new environment.
3. One JSON line is appended to deploys/history.jsonl. The agent reads this file to
   answer "what changed recently?", the first question in any incident.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SERVICES = ("gateway-service", "order-service", "payment-service")
INFRA = Path("infra")
RUNTIME = INFRA / "runtime"
HISTORY = Path("deploys/history.jsonl")


def read_env(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines (comments and blanks ignored). Missing file -> {}."""
    if not path.exists():
        return {}
    env: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


def parse_assignments(items: list[str]) -> dict[str, str]:
    """["A=1", "B=x"] -> {"A": "1", "B": "x"}; rejects malformed items."""
    result: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key or not key.replace("_", "").isalnum() or not key.isupper():
            raise ValueError(f"expected KEY=VALUE with an UPPER_CASE key, got {item!r}")
        if key == "VERSION":
            raise ValueError("set the version with the VERSION argument, not VERSION=")
        result[key] = value
    return result


def plan_deploy(
    service: str,
    version: str,
    changes: dict[str, str],
    reset: bool,
    infra: Path = INFRA,
    runtime: Path = RUNTIME,
) -> tuple[dict[str, str], dict]:
    """Work out the new override file contents and the history record. No side effects."""
    defaults = read_env(infra / "env" / f"{service}.env")
    current = read_env(runtime / f"{service}.env")
    previous_version = current.get("VERSION", defaults.get("VERSION", "unknown"))

    overrides = {} if reset else {k: v for k, v in current.items() if k != "VERSION"}
    overrides |= changes
    effective = defaults | overrides  # what the service will actually run with

    changed = {
        k: v for k, v in effective.items() if k != "VERSION" and (defaults | current).get(k) != v
    }
    record = {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "service": service,
        "version": version,
        "previous_version": previous_version,
        "changed_config": changed,
        "config": {k: v for k, v in effective.items() if k != "VERSION"},
    }
    return {"VERSION": version, **overrides}, record


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by scripts/deploy.sh; overrides infra/env defaults."]
    lines += [f"{k}={v}" for k, v in values.items()]
    path.write_text("\n".join(lines) + "\n")


def append_history(record: dict, path: Path = HISTORY) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("service", choices=SERVICES)
    parser.add_argument("version")
    parser.add_argument("config", nargs="*", help="KEY=VALUE config overrides")
    parser.add_argument("--reset", action="store_true", help="drop all earlier overrides")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    parser.add_argument(
        "--history", type=Path, default=HISTORY, help="deploy log to append to (eval: per scenario)"
    )
    args = parser.parse_args(argv)

    try:
        changes = parse_assignments(args.config)
    except ValueError as e:
        parser.error(str(e))
    env, record = plan_deploy(args.service, args.version, changes, args.reset)

    print(f"Deploying {args.service} {record['previous_version']} -> {args.version}")
    if record["changed_config"]:
        print(f"  config changes: {record['changed_config']}")
    if args.dry_run:
        print(json.dumps(record, indent=2))
        return 0

    write_env(RUNTIME / f"{args.service}.env", env)
    cmd = [
        "docker",
        "compose",
        "-f",
        str(INFRA / "docker-compose.yml"),
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--force-recreate",
        args.service,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        print(f"docker compose failed:\n{result.stderr}", file=sys.stderr)
        return 1
    append_history(record, args.history)
    print(f"  recorded in {args.history}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
