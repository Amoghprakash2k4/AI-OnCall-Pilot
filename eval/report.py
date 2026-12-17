"""Turn results.jsonl into a Markdown report; with several folders, a comparison.

    uv run python -m eval.report eval/results/flash-lite-t0.1
    uv run python -m eval.report eval/results/flash-lite-t0.1 eval/results/groq-t0.1

Metrics (per run, then averaged):
- correct: right root_cause_service AND the judge says the root cause is correct
  (the headline number); service / category: exact-match accuracies
- fix_ok, grounded: judge's view of the fix and of the evidence (no invented facts)
- calibration: is confidence higher when the agent is right? Brier score =
  mean((confidence - correct)^2): 0 is perfect; always saying 0.5 scores 0.25
"""

import statistics
import sys
from collections import defaultdict
from pathlib import Path

from eval.run import read_rows
from eval.score import EvalRow
from faults.scenario import load_scenarios


def pct(values: list[bool]) -> str:
    return f"{sum(values) / len(values):.0%}" if values else "n/a"


def judged(rows: list[EvalRow]) -> list[EvalRow]:
    return [r for r in rows if r.verdict is not None]


def brier(rows: list[EvalRow]) -> float | None:
    rows = judged(rows)
    if not rows:
        return None
    return statistics.fmean((r.confidence - float(bool(r.correct))) ** 2 for r in rows)


def summary(rows: list[EvalRow]) -> dict[str, str]:
    """The headline numbers for one set of runs."""
    j = judged(rows)
    b = brier(rows)
    return {
        "runs": str(len(rows)),
        "correct": pct([bool(r.correct) for r in j]),
        "service": pct([r.service_correct for r in rows]),
        "category": pct([r.category_correct for r in rows]),
        "fix_ok": pct([r.verdict.fix_ok for r in j]),
        "grounded": pct([r.verdict.evidence_grounded for r in j]),
        "median steps": f"{statistics.median(r.steps for r in rows):.0f}" if rows else "n/a",
        "median time": f"{statistics.median(r.wall_time_s for r in rows):.0f}s" if rows else "n/a",
        "mean tokens": f"{statistics.fmean(r.input_tokens + r.output_tokens for r in rows):,.0f}"
        if rows
        else "n/a",
        "brier": f"{b:.3f}" if b is not None else "n/a",
    }


def table(header: list[str], body: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(lines)


def calibration(rows: list[EvalRow]) -> str:
    j = judged(rows)
    buckets = [(0.0, 0.5), (0.5, 0.8), (0.8, 0.95), (0.95, 1.01)]
    body = []
    for lo, hi in buckets:
        b = [r for r in j if lo <= r.confidence < hi]
        label = f"{lo:.2f}-{min(hi, 1.0):.2f}"
        body.append([label, str(len(b)), pct([bool(r.correct) for r in b])])
    right = [r.confidence for r in j if r.correct]
    wrong = [r.confidence for r in j if not r.correct]
    mean = lambda xs: f"{statistics.fmean(xs):.2f}" if xs else "n/a"  # noqa: E731
    return (
        table(["confidence", "runs", "actually correct"], body)
        + f"\n\nMean confidence when correct: {mean(right)}; when wrong: {mean(wrong)}. "
        f"Brier score: {summary(rows)['brier']}."
    )


def report(folder: Path) -> str:
    rows = read_rows(folder / "results.jsonl")
    if not rows:
        return f"# Eval {folder.name}\n\nNo results yet."
    titles = {s.id: s.title for s in load_scenarios()}
    first = rows[0]
    s = summary(rows)
    out = [
        f"# Eval: {folder.name}",
        "",
        f"Agent **{first.provider}/{first.model}** at temperature {first.temperature}, "
        f"tools {first.tools}; "
        f"judge {first.judge_model}. {len(rows)} runs, "
        f"{min(r.started_at for r in rows):%Y-%m-%d %H:%M} to "
        f"{max(r.started_at for r in rows):%H:%M} UTC.",
        "",
        "## Summary",
        "",
        table(list(s), [list(s.values())]),
        "",
        "## Per scenario",
        "",
    ]
    by_scenario: dict[str, list[EvalRow]] = defaultdict(list)
    for r in rows:
        by_scenario[r.scenario_id].append(r)
    body = []
    for sid, rs in by_scenario.items():
        cats = defaultdict(int)
        for r in rs:
            cats[(r.diagnosis or {}).get("category", "none")] += 1
        sm = summary(rs)
        body.append(
            [
                f"{sid}",
                f"{sum(bool(r.correct) for r in rs)}/{len(rs)}",
                sm["service"],
                sm["category"],
                ", ".join(f"{c}×{n}" for c, n in sorted(cats.items(), key=lambda x: -x[1])),
                f"{statistics.fmean(r.confidence for r in rs):.2f}",
                sm["median steps"],
                sm["median time"],
            ]
        )
    out += [
        table(
            [
                "scenario",
                "correct",
                "service",
                "category",
                "categories given",
                "mean conf",
                "steps",
                "time",
            ],
            body,
        ),
        "",
        "## Calibration",
        "",
        calibration(rows),
        "",
        "## Runs that were not correct",
        "",
    ]
    misses = [r for r in rows if r.correct is not True]
    for r in misses:
        d = r.diagnosis or {}
        why = r.verdict.reasoning if r.verdict else f"not judged: {r.judge_error}"
        out += [
            f"- **{r.scenario_id}** run {r.repeat} (`{r.run_id}`): said "
            f"`{d.get('root_cause_service')}` / `{d.get('category')}` "
            f"(conf {r.confidence:.2f}), judge: {r.verdict.root_cause if r.verdict else '?'}.",
            f"  - Agent: {d.get('root_cause', '(no diagnosis)')}",
            f"  - Judge: {why}",
        ]
    if not misses:
        out.append("None.")
    out += ["", "Scenarios: " + "; ".join(f"`{k}` = {v}" for k, v in titles.items()), ""]
    audit = folder / "audit.md"  # a human's review of the judge, kept across regenerations
    if audit.exists():
        out += ["", audit.read_text().strip(), ""]
    return "\n".join(out)


def comparison(folders: list[Path]) -> str:
    sets = {f.name: read_rows(f / "results.jsonl") for f in folders}
    keys = list(summary(next(iter(sets.values()))))
    body = [[name, *summary(rows).values()] for name, rows in sets.items()]
    scenario_ids = list(dict.fromkeys(r.scenario_id for rows in sets.values() for r in rows))
    per = []
    for sid in scenario_ids:
        cells = []
        for rows in sets.values():
            rs = [r for r in rows if r.scenario_id == sid]
            cells.append(f"{sum(bool(r.correct) for r in rs)}/{len(rs)}" if rs else "-")
        per.append([sid, *cells])
    return "\n".join(
        [
            "# Eval comparison",
            "",
            table(["eval", *keys], body),
            "",
            "## Correct runs per scenario",
            "",
            table(["scenario", *sets], per),
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    folders = [Path(a) for a in (argv if argv is not None else sys.argv[1:])]
    if not folders:
        print(__doc__)
        return 1
    if len(folders) == 1:
        text = report(folders[0])
        (folders[0] / "report.md").write_text(text)
    else:
        text = comparison(folders)
        (folders[0].parent / "comparison.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
