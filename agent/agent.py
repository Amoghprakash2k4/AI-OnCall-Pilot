"""The agent loop (Milestone 3).

    ┌──────────────────────────────────────────────────────────────┐
    │ messages = [task: the alert]                                  │
    │ repeat up to MAX_STEPS:                                       │
    │   reply = LLM(system prompt, messages, tools)   ← model decides│
    │   if reply calls submit_diagnosis with a valid Diagnosis: done│
    │   run the other tool calls (in parallel)        ← our code acts│
    │   append reply + tool results to messages                     │
    │ last step: only submit_diagnosis is offered, so it must answer│
    └──────────────────────────────────────────────────────────────┘

The model never touches Prometheus/Loki/Jaeger itself: it asks, we run the tool,
we show it the result. All decisions about WHAT to look at next are the model's;
the loop only enforces limits (steps, tokens) and validates the final answer.

Every run is saved to agent/runs/<run_id>.json after each step, with each thought,
tool call, result and token count, so you can replay why it concluded what it did.
"""

import copy
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from agent.diagnose_v1 import parse_diagnosis
from agent.llm.base import LLMClient, Message, ToolCall, ToolSpec
from agent.llm.errors import LLMError
from agent.models import CATEGORY_GUIDE, Alert, Category, Diagnosis, FixRisk
from agent.tools import SERVICES
from agent.tools.registry import ToolSource

SUBMIT = "submit_diagnosis"
DEFAULT_TEMPERATURE = 0.1

SYSTEM_PROMPT = """\
You are a senior Site Reliability Engineer investigating a production alert.

System: gateway-service -> order-service -> payment-service. order-service also uses a \
Postgres database. All are Spring Boot services with timeouts and circuit breakers on \
their outgoing calls. A load generator sends steady traffic to gateway-service.

You have read-only tools for metrics, logs, traces and deploy history. Investigate, \
then call submit_diagnosis exactly once with your conclusion.

How to investigate:
1. Start broad: get_service_health for the alerting service and the services it calls, \
and get_recent_deploys. Call independent tools in the same turn; they run in parallel.
2. Follow the evidence down the call chain. The alerting service is often only where \
the symptom shows; the cause is usually a dependency that is slow, down or erroring, \
or a recent change.
3. get_slow_traces shows where time is spent and which span fails. search_logs \
(level="error" first) shows the actual errors. query_metrics confirms when something \
started or tests a hypothesis.
4. Base conclusions on tool results, not assumptions. Before submitting, have at least \
two independent pieces of evidence for the cause (e.g. traces AND logs, or a metric AND \
a deploy). Compare against normal: a healthy request takes well under 100ms.
5. If the evidence stays weak or contradictory, submit category "unknown" with \
confidence 0.3 or lower. A wrong confident answer is worse than an honest "unknown".
6. Be efficient. As soon as two independent pieces of evidence agree on the cause, \
submit. Most investigations need 3 to 6 steps. Don't keep searching for extra \
confirmation of a cause you have already shown.

submit_diagnosis rules:
- root_cause_service: where the fault originates (a service or "postgres"), not where \
the alert fired.
- evidence: concrete facts with numbers, each naming the tool it came from, e.g. \
"get_slow_traces(gateway-service): 85% of self-time in payment-service 'POST /charge'".
- category: by the mechanism of the fault (see Categories below).
- fix_risk: low = safe and reversible (rollback, restart); medium = changes behaviour \
or capacity; high = could lose data or cause an outage.
- proposed_action: you can propose ONE of two actions; a human approves it before it runs:
  rollback_deploy(service) when a recent deploy of that service (its code or its config) \
caused the problem; restart_service(service) when the service is stopped/crashed, or its \
process is in a bad state that a restart clears (memory leak, runaway CPU, a setting \
changed at runtime that a restart restores). Use null when neither would fix the root \
cause (e.g. a database lock, an external dependency) or when there is no real incident.

You have at most {max_steps} steps (one step = one reply from you). Never repeat an \
identical tool call.

Categories:
""" + CATEGORY_GUIDE.replace("{", "{{").replace("}", "}}")

NUDGE = (
    "You replied without calling a tool. Continue investigating with the tools, or call "
    f"{SUBMIT} if you have enough evidence."
)
LAST_STEP = (
    "This is your last step. Call {submit} now with your best assessment from the "
    "evidence so far. If the cause is not clear, use category 'unknown' and low confidence."
)

StopReason = Literal["diagnosis", "max_steps", "max_tokens", "llm_error"]


# ------------------------------------------------------------------ run record


class ToolCallRecord(BaseModel):
    name: str
    arguments: dict[str, Any]
    ok: bool
    result: str
    result_chars: int
    latency_ms: float


class StepRecord(BaseModel):
    step: int
    thought: str  # any text the model wrote alongside its tool calls
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    input_tokens: int
    output_tokens: int
    llm_latency_ms: float
    note: str | None = None  # e.g. "no tool call", "invalid diagnosis", "last step"


class RunRecord(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    status: Literal["running", "done"] = "running"
    stop_reason: StopReason | None = None
    alert: Alert
    provider: str
    model: str
    max_steps: int
    max_tokens: int
    steps: list[StepRecord] = Field(default_factory=list)
    diagnosis: Diagnosis | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    wall_time_s: float = 0.0
    error: str | None = None  # set when stop_reason is llm_error
    messages: list[dict[str, Any]] = Field(default_factory=list)  # the full transcript

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


# ------------------------------------------------------------------ the final-answer tool


def submit_spec() -> ToolSpec:
    """submit_diagnosis: its parameters ARE the Diagnosis schema, so the model's final
    answer arrives as structured arguments that Pydantic validates."""
    return ToolSpec(
        name=SUBMIT,
        description="Submit your final diagnosis. Call this exactly once, when you have "
        "enough evidence (or when told it is your last step). Ends the investigation.",
        parameters=inline_refs(Diagnosis.model_json_schema()),
    )


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace {"$ref": "#/$defs/X"} with the definition itself and drop titles.
    Pydantic puts enums in $defs; some providers' tool schemas don't follow $ref."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                target = copy.deepcopy(defs[node["$ref"].split("/")[-1]])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return resolve({**target, **extra})
            return {k: resolve(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


def build_task(alert: Alert, now: datetime) -> str:
    minutes = max(0, int((now - alert.started_at).total_seconds() // 60))
    return (
        "ALERT FIRING\n"
        f"name: {alert.name}\nservice: {alert.service}\nseverity: {alert.severity.value}\n"
        f"started_at: {alert.started_at.isoformat()} ({minutes} min ago)\n"
        f"description: {alert.description}\n\n"
        f"Current time: {now.isoformat(timespec='seconds')}\n"
        f"Services you can query: {', '.join(SERVICES)} (postgres has no telemetry of its "
        "own; see it through order-service's DB spans, pool metrics and logs).\n"
        f"Investigate and call {SUBMIT}."
    )


# ------------------------------------------------------------------ the loop


async def investigate(
    alert: Alert,
    llm: LLMClient,
    registry: ToolSource,
    *,
    max_steps: int = 12,
    max_tokens: int = 200_000,
    temperature: float = DEFAULT_TEMPERATURE,
    runs_dir: Path | None = Path("agent/runs"),
    on_step: Callable[[StepRecord], None] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    checkpoint: Callable[[RunRecord], None] | None = None,
    resume: RunRecord | None = None,
) -> RunRecord:
    """Investigate `alert` with tools until a Diagnosis is submitted or a limit is hit.

    Always returns a RunRecord with a diagnosis: if the model never submits a valid
    one, the diagnosis is 'unknown' with confidence 0 and the reason in root_cause.

    Durable runs (Milestone 6): `checkpoint(run)` is called after every step with the
    full state (steps + transcript). Pass that saved run back as `resume` after a crash
    and the loop continues from the next step: finished steps (and their LLM calls and
    tool calls) are not repeated.
    """
    clock = time.perf_counter()
    if resume is not None and resume.status != "done":
        run = resume.model_copy(deep=True)
        messages = [Message.model_validate(m) for m in run.messages]
        first_step, elapsed_before = len(run.steps) + 1, run.wall_time_s
    else:
        run = RunRecord(
            run_id=new_run_id(),
            started_at=now(),
            alert=alert,
            provider=llm.provider,
            model=llm.model,
            max_steps=max_steps,
            max_tokens=max_tokens,
        )
        messages = [Message.user(build_task(alert, now()))]
        first_step, elapsed_before = 1, 0.0
    if resume is not None and resume.status == "done":
        return resume  # already finished: nothing to do
    system = SYSTEM_PROMPT.format(max_steps=max_steps)
    all_tools = [*registry.specs(), submit_spec()]

    def save() -> None:
        run.wall_time_s = round(elapsed_before + time.perf_counter() - clock, 1)
        run.messages = [m.model_dump(exclude_defaults=True) for m in messages]
        if runs_dir is not None:
            runs_dir.mkdir(parents=True, exist_ok=True)
            (runs_dir / f"{run.run_id}.json").write_text(run.model_dump_json(indent=2))
        if checkpoint is not None:
            checkpoint(run)

    for step_no in range(first_step, max_steps + 1):
        # Last chance: offer only submit_diagnosis, so the model has to answer.
        last = step_no == max_steps or run.total_tokens >= max_tokens
        if last:
            messages.append(Message.user(LAST_STEP.format(submit=SUBMIT)))
        try:
            reply = await llm.generate(
                system,
                messages,
                tools=[submit_spec()] if last else all_tools,
                temperature=temperature,
            )
        except LLMError as e:
            # e.g. quota used up after all retries: keep what we learned, don't crash
            run.error = f"{type(e).__name__}: {e}"
            return _finish(run, _give_up("llm_error"), "llm_error", save)
        run.input_tokens += reply.input_tokens
        run.output_tokens += reply.output_tokens
        step = StepRecord(
            step=step_no,
            thought=reply.text,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            llm_latency_ms=reply.latency_ms,
            note="last step" if last else None,
        )
        messages.append(Message.assistant(reply.text, reply.tool_calls))

        diagnosis = None
        if not reply.tool_calls:
            diagnosis = _diagnosis_from_text(reply.text)  # some models answer in plain JSON
            if diagnosis is None:
                step.note = "no tool call"
                messages.append(Message.user(NUDGE))
        else:
            diagnosis = await _run_calls(reply.tool_calls, registry, messages, step)

        run.steps.append(step)
        if on_step:
            on_step(step)
        if diagnosis is not None:
            return _finish(run, diagnosis, "diagnosis", save)
        save()
        if last:
            reason: StopReason = "max_tokens" if run.total_tokens >= max_tokens else "max_steps"
            return _finish(run, _give_up(reason), reason, save)

    raise AssertionError("unreachable: the last step always finishes the run")


async def _run_calls(
    calls: list[ToolCall], registry: ToolSource, messages: list[Message], step: StepRecord
) -> Diagnosis | None:
    """Run the tool calls of one reply; return a Diagnosis if a valid one was submitted."""
    results = {
        r.call.id: r for r in await registry.call_all([c for c in calls if c.name != SUBMIT])
    }
    diagnosis = None
    for call in calls:  # results go back in the order the model asked
        if call.name == SUBMIT:
            try:
                diagnosis = Diagnosis.model_validate(call.arguments)
                ok, content = True, "Diagnosis accepted."
            except ValidationError as e:
                problems = "; ".join(
                    f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()
                )
                ok, content = False, f"Error: invalid diagnosis, fix and resubmit: {problems}"
                step.note = "invalid diagnosis"
            latency = 0.0
        else:
            r = results[call.id]
            ok, content, latency = r.ok, r.content, r.latency_ms
        messages.append(Message.tool_result(call, content))
        step.tool_calls.append(
            ToolCallRecord(
                name=call.name,
                arguments=call.arguments,
                ok=ok,
                result=content,
                result_chars=len(content),
                latency_ms=latency,
            )
        )
    return diagnosis


def _diagnosis_from_text(text: str) -> Diagnosis | None:
    if "{" not in text:
        return None
    try:
        return parse_diagnosis(text[text.index("{") : text.rindex("}") + 1])
    except (ValidationError, ValueError):
        return None


def _give_up(reason: StopReason) -> Diagnosis:
    return Diagnosis(
        root_cause=f"Investigation stopped ({reason}) before a valid diagnosis was submitted.",
        category=Category.UNKNOWN,
        confidence=0.0,
        evidence=[],
        suggested_fix="Investigate manually; see the run record for what was checked.",
        fix_risk=FixRisk.LOW,
    )


def _finish(
    run: RunRecord, diagnosis: Diagnosis, reason: StopReason, save: Callable[[], None]
) -> RunRecord:
    run.diagnosis = diagnosis
    run.stop_reason = reason
    run.status = "done"
    run.finished_at = datetime.now(UTC)
    save()
    return run


def summarize_args(arguments: dict[str, Any], limit: int = 90) -> str:
    """'service=order-service, minutes_back=15' for printing a call on one line."""
    text = ", ".join(
        f"{k}={json.dumps(v) if not isinstance(v, str) else v}" for k, v in arguments.items()
    )
    return text if len(text) <= limit else text[: limit - 1] + "…"
