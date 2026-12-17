"""CLI: investigate an alert with the agent and print each step live.

    python -m agent.investigate --alert HighLatency --service gateway-service

If Prometheus has that alert firing, its real start time and description are used;
otherwise the investigation runs on a manually described alert.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime

import httpx

from agent.agent import DEFAULT_TEMPERATURE, RunRecord, StepRecord, investigate, summarize_args
from agent.config import get_settings
from agent.llm import LLMError, create_llm_client
from agent.models import Alert, Severity
from agent.tools import SERVICES
from agent.tools.sources import TOOL_MODES, open_tools


async def alert_from_prometheus(
    http: httpx.AsyncClient, prometheus_url: str, name: str, service: str
) -> Alert:
    """The matching firing (or pending) alert from Prometheus, or a manual stand-in."""
    try:
        resp = await http.get(prometheus_url.rstrip("/") + "/api/v1/alerts")
        for a in resp.json()["data"]["alerts"]:
            labels = a["labels"]
            if labels.get("alertname") == name and labels.get("service") == service:
                return Alert(
                    name=name,
                    service=service,
                    severity=labels.get("severity", "critical"),
                    started_at=a["activeAt"],
                    description=a["annotations"].get("description", "")
                    + ("" if a["state"] == "firing" else f" (state: {a['state']})"),
                )
    except (httpx.HTTPError, KeyError, ValueError) as e:
        print(f"(could not read alerts from Prometheus: {e})", file=sys.stderr)
    return Alert(
        name=name,
        service=service,
        severity=Severity.CRITICAL,
        started_at=datetime.now(UTC),
        description=f"{name} reported on {service} (not found firing in Prometheus; "
        "investigation started manually).",
    )


def print_step(step: StepRecord) -> None:
    tokens = step.input_tokens + step.output_tokens
    note = f"  [{step.note}]" if step.note else ""
    print(f"\nStep {step.step}  ({step.llm_latency_ms / 1000:.1f}s, {tokens:,} tokens){note}")
    if step.thought.strip():
        print(f"  thinks: {step.thought.strip()[:400]}")
    for c in step.tool_calls:
        mark = "→" if c.ok else "✗"
        print(
            f"  {mark} {c.name}({summarize_args(c.arguments)})"
            f"  {c.result_chars:,} chars, {c.latency_ms:.0f}ms"
        )
        if not c.ok:
            print(f"      {c.result[:300]}")
    sys.stdout.flush()


def print_result(run: RunRecord) -> None:
    d = run.diagnosis
    assert d is not None
    print("\n" + "=" * 72)
    print(f"Root cause:  {d.root_cause}")
    print(f"Service:     {d.root_cause_service}")
    print(f"Category:    {d.category.value}   (confidence {d.confidence:.2f})")
    print("Evidence:")
    for item in d.evidence:
        print(f"  - {item}")
    print(f"Fix:         {d.suggested_fix}   [risk: {d.fix_risk.value}]")
    tool_calls = sum(len(s.tool_calls) for s in run.steps)
    print(
        f"\n{run.provider}/{run.model} · stopped by {run.stop_reason} · {len(run.steps)} steps, "
        f"{tool_calls} tool calls · {run.input_tokens:,} in / {run.output_tokens:,} out tokens"
        f" · {run.wall_time_s:.0f}s"
    )


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    llm = create_llm_client(settings)
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        alert = await alert_from_prometheus(
            http, str(settings.prometheus_url), args.alert, args.service
        )
        print(f"Investigating {alert.name} on {alert.service}: {alert.description}")
        print(f"({llm.provider}/{llm.model}, max {args.max_steps} steps, tools: {args.tools})")
        async with open_tools(args.tools, settings, http) as registry:
            run = await investigate(
                alert,
                llm,
                registry,
                max_steps=args.max_steps,
                max_tokens=settings.agent_max_tokens,
                temperature=args.temperature,
                runs_dir=settings.agent_runs_dir,
                on_step=print_step,
            )
    print_result(run)
    if run.error:
        print(f"\nStopped early: {run.error[:500]}", file=sys.stderr)
    print(f"Run saved to {settings.agent_runs_dir / (run.run_id + '.json')}")
    return 0 if run.stop_reason == "diagnosis" else 1


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Investigate an alert with the agent.")
    parser.add_argument("--alert", required=True, help="alert name, e.g. HighLatency")
    parser.add_argument("--service", required=True, choices=SERVICES)
    parser.add_argument("--max-steps", type=int, default=settings.agent_max_steps)
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE)
    parser.add_argument(
        "--tools", choices=TOOL_MODES, default="local", help="run tools in-process or via MCP"
    )
    args = parser.parse_args(argv)
    try:
        return asyncio.run(main_async(args))
    except (LLMError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
