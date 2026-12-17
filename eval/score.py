"""Score one agent run against its scenario: exact matches + the judge's verdict.

Headline metric, `correct`: the agent named the right service AND the judge says the
root cause is correct. Category is reported separately: it is stricter (the boundary
between e.g. downstream_failure and config_error is a judgment call), so it is a
secondary metric, not part of the headline.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from agent.agent import RunRecord
from eval.judge import JUDGE_REV, Verdict
from faults.scenario import Scenario


class EvalRow(BaseModel):
    """One line of results.jsonl: everything the report needs about one run."""

    scenario_id: str
    repeat: int
    run_id: str
    started_at: datetime
    provider: str
    model: str
    temperature: float
    tools: str = "local"  # where the tools ran: local (in-process) or mcp
    judge_model: str | None
    stop_reason: str | None
    steps: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    wall_time_s: float
    diagnosis: dict[str, Any] | None
    expected_services: list[str | None]
    expected_categories: list[str]
    service_correct: bool
    category_correct: bool
    confidence: float
    verdict: Verdict | None = None
    judge_error: str | None = None
    judge_rev: int = 1  # which judge version produced `verdict` (eval.judge.JUDGE_REV)

    @property
    def correct(self) -> bool | None:
        """None when the judge failed: such runs are left out of accuracy, and reported."""
        if self.verdict is None:
            return None
        return self.service_correct and self.verdict.root_cause == "correct"


def score_run(
    scenario: Scenario,
    run: RunRecord,
    repeat: int,
    temperature: float,
    verdict: Verdict | None,
    judge_model: str | None,
    judge_error: str | None = None,
    tools: str = "local",
) -> EvalRow:
    d = run.diagnosis
    service = d.root_cause_service if d else None
    if isinstance(service, str):
        service = service.strip().lower() or None
    return EvalRow(
        scenario_id=scenario.id,
        repeat=repeat,
        run_id=run.run_id,
        started_at=run.started_at,
        provider=run.provider,
        model=run.model,
        temperature=temperature,
        tools=tools,
        judge_model=judge_model,
        stop_reason=run.stop_reason,
        steps=len(run.steps),
        tool_calls=sum(len(s.tool_calls) for s in run.steps),
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        wall_time_s=run.wall_time_s,
        diagnosis=d.model_dump(mode="json") if d else None,
        expected_services=scenario.expected.services,
        expected_categories=[c.value for c in scenario.expected.categories],
        service_correct=service in scenario.expected.services,
        category_correct=d is not None and d.category in scenario.expected.categories,
        confidence=d.confidence if d else 0.0,
        verdict=verdict,
        judge_error=judge_error,
        judge_rev=JUDGE_REV,
    )
