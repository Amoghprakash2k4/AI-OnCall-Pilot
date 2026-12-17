"""Inject one fault by hand, wait for its alert, and (unless --keep) undo it.

    uv run python -m faults.inject --list
    uv run python -m faults.inject payment_latency            # inject, wait, undo
    uv run python -m faults.inject payment_latency --keep     # leave it broken
    uv run python -m faults.inject payment_latency --undo     # undo a kept fault

No LLM is involved: this checks that a scenario really produces its alert. To run the
agent on it, use --keep, then `make investigate A=<alert> S=<service>`.
"""

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

from agent.config import get_settings
from faults.actions import FaultError, run_actions, wait_for_alert, wait_for_quiet
from faults.scenario import Scenario, load_scenarios

HISTORY = Path("deploys/history.jsonl")  # manual injections go to the normal deploy log


async def check(scenario: Scenario, keep: bool, undo_only: bool) -> int:
    prometheus = str(get_settings().prometheus_url)
    async with httpx.AsyncClient() as http:
        if undo_only:
            await run_actions(scenario.undo, http, HISTORY)
            print("undone")
            return 0
        print(f"[{scenario.id}] {scenario.title}\ninjecting...")
        try:
            await run_actions(scenario.inject, http, HISTORY)
            if scenario.alert.synthetic:
                print(f"synthetic alert {scenario.alert.name}: nothing to wait for")
            else:
                a = scenario.alert
                print(f"waiting for {a.name} on {a.service} (up to {a.timeout_seconds}s)...")
                alert = await wait_for_alert(
                    http,
                    prometheus,
                    a.name,
                    a.service,
                    a.timeout_seconds,
                    on_tick=lambda t: print(f"  {t:.0f}s", end="\r", flush=True),
                )
                print(f"FIRING: {alert['annotations'].get('description', '')}")
        except FaultError as e:
            print(f"FAILED: {e}", file=sys.stderr)
            keep = False
            failed = True
        else:
            failed = False
        if keep:
            print(f"left broken; undo with: python -m faults.inject {scenario.id} --undo")
            return 0
        print("undoing, waiting for all alerts to clear...")
        await run_actions(scenario.undo, http, HISTORY)
        await wait_for_quiet(http, prometheus)
        print("system healthy again")
        return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scenario", nargs="?")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--keep", action="store_true", help="leave the fault in place")
    parser.add_argument("--undo", action="store_true", help="only run the undo actions")
    args = parser.parse_args(argv)
    if args.list or not args.scenario:
        for s in load_scenarios():
            print(f"{s.id:<20} {s.alert.name}[{s.alert.service}]  {s.title}")
        return 0
    (scenario,) = load_scenarios(ids=[args.scenario])
    return asyncio.run(check(scenario, args.keep, args.undo))


if __name__ == "__main__":
    sys.exit(main())
