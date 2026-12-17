"""The agent loop with a scripted FakeLLMClient and fake tools: no network, no keys."""

import json
from pathlib import Path

import httpx
from pydantic import BaseModel

from agent.agent import SUBMIT, investigate, submit_spec
from agent.config import Settings
from agent.llm.base import LLMResponse, ToolCall
from agent.llm.fake import FakeLLMClient
from agent.models import Alert, Category
from agent.tools import Tool, ToolContext, ToolError, ToolRegistry

DIAGNOSIS = {
    "root_cause": "payment-service is slow (3s per charge)",
    "root_cause_service": "payment-service",
    "category": "downstream_failure",
    "confidence": 0.9,
    "evidence": ["get_slow_traces: 95% self-time in payment-service POST /charge"],
    "suggested_fix": "Roll back payment-service",
    "fix_risk": "low",
}


class ServiceArg(BaseModel):
    service: str


async def health(ctx: ToolContext, args: ServiceArg) -> str:
    """Health of a service."""
    return f"{args.service}: UP, p99 2.1s"


async def traces(ctx: ToolContext, args: ServiceArg) -> str:
    """Slow traces."""
    return "most self-time: payment-service 'POST /charge' 2.05s"


async def broken(ctx: ToolContext, args: ServiceArg) -> str:
    """A tool whose backend is down."""
    raise ToolError("Could not reach Loki")


def registry() -> ToolRegistry:
    ctx = ToolContext(Settings(_env_file=None), httpx.AsyncClient())
    return ToolRegistry(
        [
            Tool("get_service_health", ServiceArg, health),
            Tool("get_slow_traces", ServiceArg, traces),
            Tool("search_logs", ServiceArg, broken),
        ],
        ctx,
    )


def tool_reply(*calls: tuple[str, dict], text: str = "") -> LLMResponse:
    return LLMResponse(
        text=text,
        input_tokens=1000,
        output_tokens=100,
        tool_calls=[ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(calls)],
    )


async def test_two_tools_then_answer(alert: Alert, tmp_path: Path) -> None:
    llm = FakeLLMClient(
        [
            tool_reply(
                ("get_service_health", {"service": "gateway-service"}),
                ("get_slow_traces", {"service": "gateway-service"}),
                text="Checking health and traces.",
            ),
            tool_reply((SUBMIT, DIAGNOSIS)),
        ]
    )
    seen = []
    run = await investigate(alert, llm, registry(), runs_dir=tmp_path, on_step=seen.append)

    assert run.stop_reason == "diagnosis"
    assert run.diagnosis.root_cause_service == "payment-service"
    assert [s.step for s in seen] == [1, 2]
    # step 2's request contained: task, the assistant's tool calls, both results in order
    msgs = llm.calls[1].messages
    assert [m.role for m in msgs] == ["user", "assistant", "tool", "tool"]
    assert msgs[2].content == "gateway-service: UP, p99 2.1s"
    assert msgs[3].content.startswith("most self-time")
    assert msgs[2].tool_call_id == "c0" and msgs[3].tool_call_id == "c1"
    # the tools offered: ours + submit_diagnosis
    assert [t.name for t in llm.calls[0].tools][-1] == SUBMIT
    # the run record on disk
    saved = json.loads((tmp_path / f"{run.run_id}.json").read_text())
    assert saved["status"] == "done"
    assert saved["steps"][0]["thought"] == "Checking health and traces."
    assert saved["steps"][0]["tool_calls"][1]["result_chars"] > 0
    assert saved["input_tokens"] == 2000


async def test_tool_error_is_sent_back_not_raised(alert: Alert) -> None:
    llm = FakeLLMClient(
        [tool_reply(("search_logs", {"service": "x"})), tool_reply((SUBMIT, DIAGNOSIS))]
    )
    run = await investigate(alert, llm, registry(), runs_dir=None)
    assert run.stop_reason == "diagnosis"
    error_msg = llm.calls[1].messages[-1]
    assert error_msg.role == "tool" and "Could not reach Loki" in error_msg.content
    assert run.steps[0].tool_calls[0].ok is False


async def test_invalid_diagnosis_gets_error_then_resubmits(alert: Alert) -> None:
    bad = DIAGNOSIS | {"confidence": 7}
    llm = FakeLLMClient([tool_reply((SUBMIT, bad)), tool_reply((SUBMIT, DIAGNOSIS))])
    run = await investigate(alert, llm, registry(), runs_dir=None)
    assert len(run.steps) == 2 and run.steps[0].note == "invalid diagnosis"
    assert "confidence" in llm.calls[1].messages[-1].content


async def test_step_limit_forces_final_answer(alert: Alert) -> None:
    looping = [tool_reply(("get_service_health", {"service": "gateway-service"})) for _ in range(2)]
    llm = FakeLLMClient([*looping, tool_reply((SUBMIT, DIAGNOSIS))])
    run = await investigate(alert, llm, registry(), max_steps=3, runs_dir=None)
    assert len(llm.calls) == 3  # never more LLM calls than max_steps
    last = llm.calls[2]
    assert [t.name for t in last.tools] == [SUBMIT]  # only the answer tool on the last step
    assert "last step" in last.messages[-1].content
    assert run.stop_reason == "diagnosis"


async def test_gives_up_with_unknown_if_never_answers(alert: Alert) -> None:
    llm = FakeLLMClient([tool_reply(("get_service_health", {"service": "a"}))] * 2)
    run = await investigate(alert, llm, registry(), max_steps=2, runs_dir=None)
    assert run.stop_reason == "max_steps"
    assert run.diagnosis.category is Category.UNKNOWN and run.diagnosis.confidence == 0


async def test_token_budget_triggers_last_step(alert: Alert) -> None:
    llm = FakeLLMClient(
        [tool_reply(("get_service_health", {"service": "a"})), tool_reply((SUBMIT, DIAGNOSIS))]
    )
    run = await investigate(alert, llm, registry(), max_tokens=1000, runs_dir=None)
    assert len(llm.calls) == 2 and [t.name for t in llm.calls[1].tools] == [SUBMIT]
    assert run.stop_reason == "diagnosis"


async def test_text_reply_is_nudged(alert: Alert) -> None:
    llm = FakeLLMClient(["I think it is the database.", tool_reply((SUBMIT, DIAGNOSIS))])
    run = await investigate(alert, llm, registry(), runs_dir=None)
    assert run.steps[0].note == "no tool call"
    assert "without calling a tool" in llm.calls[1].messages[-1].content


async def test_plain_json_answer_is_accepted(alert: Alert) -> None:
    llm = FakeLLMClient([json.dumps(DIAGNOSIS)])
    run = await investigate(alert, llm, registry(), runs_dir=None)
    assert run.stop_reason == "diagnosis" and len(run.steps) == 1


def test_submit_schema_has_no_refs() -> None:
    schema = json.dumps(submit_spec().parameters)
    assert "$ref" not in schema and "$defs" not in schema
    assert "downstream_failure" in schema  # enum inlined


async def test_llm_failure_ends_run_cleanly(alert: Alert, tmp_path: Path) -> None:
    from agent.llm.errors import LLMRateLimitError

    llm = FakeLLMClient(
        [tool_reply(("get_service_health", {"service": "a"})), LLMRateLimitError("quota used up")]
    )
    run = await investigate(alert, llm, registry(), runs_dir=tmp_path)
    assert run.stop_reason == "llm_error" and "quota used up" in run.error
    assert len(run.steps) == 1  # the work done before the failure is kept
    saved = json.loads((tmp_path / f"{run.run_id}.json").read_text())
    assert saved["status"] == "done" and saved["diagnosis"]["category"] == "unknown"
