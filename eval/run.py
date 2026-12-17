"""Run the evaluation: every scenario x N repeats, scored, saved, resumable.

    uv run python -m eval.run --name flash-lite-t0.1                  # all 10 x 5
    uv run python -m eval.run --name smoke --scenarios payment_down --repeats 1
    uv run python -m eval.run --name flash-lite-t0.1 --rejudge        # (re)judge, resumable

For each scenario: inject the fault once, wait for its real alert, run the agent
`repeats` times on that live incident (the variance we measure is the LLM's), judge and
score each run, append it to results.jsonl right away, then undo the fault and wait until
all alerts clear. Rerunning with the same --name skips the runs already recorded, so a
quota error or Ctrl-C loses at most the run in progress.

Output, eval/results/<name>/:
    results.jsonl          one EvalRow per run (committed)
    report.md              written by eval.report (committed)
    runs/<run_id>.json     full agent transcripts (git-ignored, large)
    deploys/<id>.jsonl     that scenario's own deploy log (git-ignored)
"""

import argparse
import asyncio
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

from agent.agent import RunRecord, investigate
from agent.config import LLMProvider, Settings, get_settings
from agent.investigate import alert_from_prometheus
from agent.llm.base import LLMClient
from agent.llm.errors import LLMError
from agent.llm.factory import create_llm_client
from agent.models import Alert
from agent.tools.sources import TOOL_MODES, open_tools
from eval.judge import JUDGE_REV, JudgeError, judge
from eval.score import EvalRow, score_run
from faults.actions import FaultError, run_actions, wait_for_alert, wait_for_quiet
from faults.scenario import Scenario, load_scenarios

RESULTS = Path("eval/results")


class StopEval(Exception):
    """Stop the whole eval (e.g. the agent's LLM quota is used up). Resume later."""


def read_rows(path: Path) -> list[EvalRow]:
    if not path.exists():
        return []
    return [EvalRow.model_validate_json(line) for line in path.read_text().splitlines() if line]


def write_rows(path: Path, rows: list[EvalRow]) -> None:
    path.write_text("".join(r.model_dump_json() + "\n" for r in rows))


def append_row(path: Path, row: EvalRow) -> None:
    with path.open("a") as f:
        f.write(row.model_dump_json() + "\n")


def remaining_repeats(rows: list[EvalRow], scenario_id: str, repeats: int) -> list[int]:
    """Repeat numbers (1-based) not yet recorded for this scenario."""
    done = {r.repeat for r in rows if r.scenario_id == scenario_id}
    return [i for i in range(1, repeats + 1) if i not in done]


def judge_client(settings: Settings, provider: LLMProvider) -> LLMClient:
    """A client for the judge: another provider's default model, its own pacing."""
    interval = 2.0 if provider is LLMProvider.GROQ else settings.llm_min_interval_seconds
    judge_settings = settings.model_copy(
        update={
            "llm_provider": provider,
            "llm_model": None,
            "llm_min_interval_seconds": interval,
            "llm_max_attempts": 2,  # a daily-cap 429 won't clear in minutes; fail fast
        }
    )
    return create_llm_client(judge_settings)


async def current_alert(http: httpx.AsyncClient, settings: Settings, s: Scenario, t0) -> Alert:
    if s.alert.synthetic:
        return Alert(
            name=s.alert.name,
            service=s.alert.service,
            severity=s.alert.severity,
            started_at=t0,
            description=s.alert.description or s.alert.name,
        )
    return await alert_from_prometheus(
        http, str(settings.prometheus_url), s.alert.name, s.alert.service
    )


async def grade(s: Scenario, run: RunRecord, judge_llm: LLMClient) -> tuple:
    try:
        return await judge(s, run, judge_llm), None
    except (LLMError, JudgeError) as e:  # keep the run; --rejudge can grade it later
        return None, f"{type(e).__name__}: {e}"[:500]


async def run_scenario(
    s: Scenario,
    repeats: list[int],
    args: argparse.Namespace,
    out: Path,
    settings: Settings,
    agent_llm: LLMClient,
    judge_llm: LLMClient,
    http: httpx.AsyncClient,
) -> None:
    history = out / "deploys" / f"{s.id}.jsonl"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.unlink(missing_ok=True)  # each injection starts with a clean deploy log
    # The agent reads this scenario's deploy log instead of deploys/history.jsonl.
    agent_settings = settings.model_copy(update={"deploy_history_path": history})
    prometheus = str(settings.prometheus_url)

    print(f"\n=== {s.id}: {s.title}\n  injecting...", flush=True)
    try:
        await run_actions(s.inject, http, history)
        t0 = datetime.now(UTC)
        if not s.alert.synthetic:
            print(f"  waiting for {s.alert.name}[{s.alert.service}]...", flush=True)
            await wait_for_alert(
                http, prometheus, s.alert.name, s.alert.service, s.alert.timeout_seconds
            )
        async with open_tools(args.tools, agent_settings, http) as registry:
            for repeat in repeats:
                alert = await current_alert(http, settings, s, t0)
                run = await investigate(
                    alert,
                    agent_llm,
                    registry,
                    max_steps=args.max_steps,
                    max_tokens=settings.agent_max_tokens,
                    temperature=args.temperature,
                    runs_dir=out / "runs",
                )
                if run.stop_reason == "llm_error":
                    raise StopEval(f"agent LLM failed: {run.error}")
                verdict, judge_error = await grade(s, run, judge_llm)
                row = score_run(
                    s,
                    run,
                    repeat,
                    args.temperature,
                    verdict,
                    judge_llm.model,
                    judge_error,
                    tools=args.tools,
                )
                append_row(out / "results.jsonl", row)
                print_row(row)
    except FaultError as e:
        print(f"  SKIPPED: fault did not produce its alert: {e}", file=sys.stderr)
    finally:
        print("  undoing, waiting for alerts to clear...", flush=True)
        await run_actions(s.undo, http, history)
        await wait_for_quiet(http, prometheus, settle=args.cooldown)


def print_row(r: EvalRow) -> None:
    d = r.diagnosis or {}
    mark = {True: "✓", False: "✗", None: "?"}[r.correct]
    judged = r.verdict.root_cause if r.verdict else f"judge failed ({r.judge_error})"
    print(
        f"  {mark} run {r.repeat}: {d.get('root_cause_service')} / {d.get('category')} "
        f"(conf {r.confidence:.2f}) · judge: {judged} · {r.steps} steps, "
        f"{r.input_tokens + r.output_tokens:,} tokens, {r.wall_time_s:.0f}s",
        flush=True,
    )


async def rejudge(out: Path, scenarios: list[Scenario], judge_llm: LLMClient) -> None:
    """Grade again, from the saved transcripts, every run with no verdict or a verdict from
    an older judge (judge_rev < JUDGE_REV). Saves after each run, so it can be stopped and
    resumed; a failed grade keeps the old verdict. Stops at the first rate-limit error
    (e.g. Groq's daily token cap): rerun later to continue."""
    by_id = {s.id: s for s in scenarios}
    path = out / "results.jsonl"
    rows = read_rows(path)
    backup = out / "results.before-rejudge.jsonl"
    if not backup.exists():
        write_rows(backup, rows)
    todo = [i for i, r in enumerate(rows) if r.verdict is None or r.judge_rev < JUDGE_REV]
    print(f"{len(todo)} runs to (re)judge")
    for i in todo:
        row = rows[i]
        if row.scenario_id not in by_id:
            continue
        run = RunRecord.model_validate_json((out / "runs" / f"{row.run_id}.json").read_text())
        verdict, err = await grade(by_id[row.scenario_id], run, judge_llm)
        if verdict is None:
            print(f"  judge failed on {row.run_id}: {err}", file=sys.stderr)
            if "RateLimit" in (err or ""):
                print("Rate limit reached; rerun --rejudge later to continue.", file=sys.stderr)
                return
            continue
        rows[i] = row.model_copy(
            update={
                "verdict": verdict,
                "judge_error": None,
                "judge_rev": JUDGE_REV,
                "judge_model": judge_llm.model,
            }
        )
        write_rows(path, rows)
        print_row(rows[i])


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    scenarios = load_scenarios(ids=args.scenarios)
    out = RESULTS / args.name
    out.mkdir(parents=True, exist_ok=True)
    agent_llm = create_llm_client(settings)
    judge_llm = judge_client(settings, LLMProvider(args.judge_provider))
    print(
        f"agent: {agent_llm.provider}/{agent_llm.model} (temperature {args.temperature}, "
        f"tools: {getattr(args, 'tools', 'local')})"
    )
    print(f"judge: {judge_llm.provider}/{judge_llm.model}\nresults: {out}")

    if args.rejudge:
        await rejudge(out, scenarios, judge_llm)
        return 0

    rows = read_rows(out / "results.jsonl")
    todo = {s.id: remaining_repeats(rows, s.id, args.repeats) for s in scenarios}
    total = sum(len(v) for v in todo.values())
    print(f"{total} runs to do ({len(rows)} already recorded)")
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
        try:
            await wait_for_quiet(http, str(settings.prometheus_url), timeout=120, settle=0)
        except FaultError as e:
            print(f"The system is not healthy before starting: {e}", file=sys.stderr)
            return 1
        for s in scenarios:
            if not todo[s.id]:
                continue
            try:
                await run_scenario(s, todo[s.id], args, out, settings, agent_llm, judge_llm, http)
            except StopEval as e:
                print(f"\nSTOPPED: {e}\nRerun the same command later to resume.", file=sys.stderr)
                return 2
    counts = Counter(r.scenario_id for r in read_rows(out / "results.jsonl"))
    print(
        f"\ndone: {sum(counts.values())} runs recorded. Report: uv run python -m eval.report {out}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True, help="results folder name, e.g. flash-lite-t0.1")
    parser.add_argument("--scenarios", nargs="*", help="scenario ids (default: all)")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--temperature", type=float, default=0.1)
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--tools", choices=TOOL_MODES, default="local", help="local or mcp")
    parser.add_argument("--judge-provider", default="GROQ", choices=[p.value for p in LLMProvider])
    parser.add_argument(
        "--cooldown",
        type=float,
        default=60,
        help="seconds to wait after alerts clear, before the next scenario",
    )
    parser.add_argument(
        "--rejudge", action="store_true", help="(re)judge runs with no or an outdated verdict"
    )
    args = parser.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
