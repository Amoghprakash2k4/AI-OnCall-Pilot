"""LLM-as-judge: grade a diagnosis against the scenario's ground truth.

Exact match works for the service and the category. It can't tell whether "payment-service
processing delay raised to 1.5 s" and "payment-service is slow to answer /charge" are
the same root cause; that needs judgment. So a second LLM reads the ground truth, the
agent's answer and the tool outputs the agent saw, and returns a small structured verdict.

Use a DIFFERENT model from the agent's (default: Groq for a Gemini agent): a model
grading its own answers tends to agree with itself (self-preference bias).
"""

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.agent import RunRecord
from agent.llm.base import LLMClient, Message
from agent.models import CATEGORY_GUIDE
from faults.scenario import Scenario

# Bump when the judge prompt or inputs change; `eval.run --rejudge` regrades older rows.
# 1: first eval. 2: judge also sees alert start time, fairer truncation, fixed bad_deploy truth.
JUDGE_REV = 2

MAX_TOOL_OUTPUT_CHARS = 12000  # keep the judge prompt small (Groq free tier: tokens/minute)

JUDGE_SYSTEM = f"""\
You grade the answer of an automated on-call agent that investigated an incident in a \
system of three services (gateway-service -> order-service -> payment-service, plus \
Postgres). You know what was really injected (the ground truth). Grade strictly but \
fairly; wording and style do not matter, substance does.

Fields:
- root_cause:
  "correct" = names the same faulty component AND the same mechanism as the ground \
truth (e.g. "payment-service is slow", "wrong PAYMENT_URL in order-service", "memory \
leak in order-service"). Extra true details are fine.
  "partial" = right component but a vague or partly wrong mechanism, or the right cause \
mixed with a wrong main claim.
  "wrong" = wrong component, or a mechanism that would send engineers the wrong way.
  If the ground truth says there is no real incident, only an answer that says the \
system is healthy / no user impact is "correct".
- fix_ok: true if the suggested fix would resolve the incident (or is a sensible first \
step toward it) and is not harmful.
- evidence_grounded: true if every evidence item is supported by the tool outputs \
shown. false if any item states a number or fact that is not in them.
- reasoning: one or two sentences explaining the grade.

Category definitions the agent was given (for context; categories are scored separately):
{CATEGORY_GUIDE}

Reply with a single JSON object matching the JSON Schema. No text outside the JSON."""


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_cause: Literal["correct", "partial", "wrong"]
    fix_ok: bool
    evidence_grounded: bool
    reasoning: str = Field(description="One or two sentences.")


class JudgeError(Exception):
    """The judge did not return a valid Verdict, even after one repair attempt."""


def tool_outputs(run: RunRecord, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """The tool results the agent saw, oldest first. If they are too long, each result is
    cut to an equal share of `limit`, so evidence from late steps is still visible."""
    calls = [c for step in run.steps for c in step.tool_calls if c.name != "submit_diagnosis"]
    if not calls:
        return "(the agent called no tools)"
    total = sum(len(c.result) for c in calls)
    share = limit // len(calls) if total > limit else None
    parts = []
    for c in calls:
        args = ", ".join(f"{k}={v}" for k, v in c.arguments.items())
        result = c.result
        if share is not None and len(result) > share:
            result = result[:share] + " ... [truncated]"
        parts.append(f"### {c.name}({args})\n{result}")
    return "\n\n".join(parts)


def build_judge_message(scenario: Scenario, run: RunRecord) -> str:
    d = run.diagnosis
    answer = d.model_dump(mode="json") if d else None
    return (
        f"## What was injected\n{scenario.title}. {scenario.description.strip()}\n\n"
        f"## Ground truth root cause\n{scenario.expected.root_cause.strip()}\n\n"
        f"## Ground truth fix\n{scenario.expected.fix.strip()}\n\n"
        f"## Alert the agent was given\n{run.alert.name} on {run.alert.service}, started "
        f"{run.alert.started_at.isoformat(timespec='seconds')}: {run.alert.description}\n"
        f"The agent investigated at {run.started_at.isoformat(timespec='seconds')}; it also "
        "saw these times, so claims based on them count as grounded.\n\n"
        f"## The agent's diagnosis\n{json.dumps(answer, indent=2)}\n\n"
        f"## Tool outputs the agent saw\n{tool_outputs(run)}\n\n"
        f"## JSON Schema of your reply\n{json.dumps(Verdict.model_json_schema())}"
    )


def parse_verdict(text: str) -> Verdict:
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    return Verdict.model_validate_json(cleaned)


async def judge(scenario: Scenario, run: RunRecord, llm: LLMClient) -> Verdict:
    """Grade one run. Temperature 0: grading should be as repeatable as possible."""
    messages = [Message.user(build_judge_message(scenario, run))]
    for attempt in (1, 2):
        reply = await llm.generate(JUDGE_SYSTEM, messages, response_schema=Verdict, temperature=0.0)
        try:
            return parse_verdict(reply.text)
        except ValidationError as e:
            if attempt == 2:
                raise JudgeError(f"invalid verdict twice: {e}\nreply: {reply.text[:500]}") from e
            messages += [
                Message.assistant(reply.text),
                Message.user(f"That did not match the schema: {e}. Reply with only the JSON."),
            ]
    raise AssertionError("unreachable")
