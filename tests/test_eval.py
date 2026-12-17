"""Judge, scoring, resume logic and the report, with fake runs and a fake judge LLM."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent.agent import RunRecord, StepRecord, ToolCallRecord
from agent.llm.fake import FakeLLMClient
from agent.models import Alert, Diagnosis
from eval import report
from eval.judge import JudgeError, Verdict, build_judge_message, judge, tool_outputs
from eval.run import append_row, read_rows, remaining_repeats
from eval.score import score_run
from faults.scenario import load_scenarios

(PAYMENT,) = load_scenarios(ids=["payment_latency"])
(NOISY,) = load_scenarios(ids=["noisy_but_healthy"])


def make_run(service: str | None, category: str, confidence: float = 0.9) -> RunRecord:
    call = ToolCallRecord(
        name="get_slow_traces",
        arguments={"service": "gateway-service"},
        ok=True,
        result="payment-service 'POST /charge' 68%",
        result_chars=36,
        latency_ms=5,
    )
    submit = call.model_copy(update={"name": "submit_diagnosis", "result": "Diagnosis accepted."})
    return RunRecord(
        run_id="r1",
        started_at=datetime(2026, 12, 17, tzinfo=UTC),
        status="done",
        stop_reason="diagnosis",
        alert=Alert(
            name="HighLatency",
            service="gateway-service",
            severity="critical",
            started_at=datetime(2026, 12, 17, tzinfo=UTC),
            description="p99 1.8s",
        ),
        provider="FAKE",
        model="fake",
        max_steps=12,
        max_tokens=1000,
        steps=[
            StepRecord(
                step=1,
                thought="",
                tool_calls=[call],
                input_tokens=100,
                output_tokens=10,
                llm_latency_ms=1,
            ),
            StepRecord(
                step=2,
                thought="",
                tool_calls=[submit],
                input_tokens=120,
                output_tokens=50,
                llm_latency_ms=1,
            ),
        ],
        diagnosis=Diagnosis(
            root_cause="payment slow",
            root_cause_service=service,
            category=category,
            confidence=confidence,
            evidence=["get_slow_traces: 68%"],
            suggested_fix="restore delay",
            fix_risk="low",
        ),
        input_tokens=220,
        output_tokens=60,
        wall_time_s=12.0,
    )


VERDICT = Verdict(root_cause="correct", fix_ok=True, evidence_grounded=True, reasoning="ok")


def test_score_accepts_any_listed_category_and_normalises_service() -> None:
    row = score_run(PAYMENT, make_run(" Payment-Service ", "config_error"), 1, 0.1, VERDICT, "j")
    assert row.service_correct and row.category_correct and row.correct is True
    assert row.steps == 2 and row.tool_calls == 2


def test_score_wrong_service_is_not_correct_even_if_judge_says_so() -> None:
    row = score_run(PAYMENT, make_run("order-service", "downstream_failure"), 1, 0.1, VERDICT, "j")
    assert row.correct is False and row.category_correct


def test_score_null_service_accepted_for_no_incident() -> None:
    row = score_run(NOISY, make_run(None, "unknown", 0.2), 1, 0.1, VERDICT, "j")
    assert row.service_correct and row.category_correct


def test_unjudged_run_is_excluded_not_wrong() -> None:
    row = score_run(
        PAYMENT,
        make_run("payment-service", "downstream_failure"),
        1,
        0.1,
        None,
        None,
        "LLMRateLimitError: quota",
    )
    assert row.correct is None


def test_tool_outputs_skip_submit_and_truncate() -> None:
    text = tool_outputs(make_run("payment-service", "downstream_failure"))
    assert "get_slow_traces(service=gateway-service)" in text and "submit_diagnosis" not in text
    assert tool_outputs(make_run("x", "unknown"), limit=10).endswith("[truncated]")


def test_judge_sees_alert_start_time() -> None:
    msg = build_judge_message(PAYMENT, make_run("payment-service", "downstream_failure"))
    assert "started 2026-12-17T00:00:00+00:00" in msg


async def test_judge_parses_and_repairs_once() -> None:
    good = VERDICT.model_dump_json()
    llm = FakeLLMClient(["not json", good])
    verdict = await judge(PAYMENT, make_run("payment-service", "downstream_failure"), llm)
    assert verdict == VERDICT and len(llm.calls) == 2
    assert llm.calls[0].temperature == 0.0
    first = llm.calls[0].messages[0].content
    assert "Ground truth root cause" in first and "1.5 s" in first  # it sees the truth


async def test_judge_gives_up_after_two_invalid_replies() -> None:
    with pytest.raises(JudgeError):
        await judge(PAYMENT, make_run("x", "unknown"), FakeLLMClient(["{}", "{}"]))


def test_judge_message_contains_the_diagnosis() -> None:
    msg = build_judge_message(PAYMENT, make_run("payment-service", "downstream_failure"))
    assert '"root_cause_service": "payment-service"' in msg


def test_new_rows_carry_the_current_judge_revision() -> None:
    from eval.judge import JUDGE_REV

    row = score_run(PAYMENT, make_run("payment-service", "unknown"), 1, 0.1, VERDICT, "j")
    assert row.judge_rev == JUDGE_REV
    old = json.loads(row.model_dump_json())
    del old["judge_rev"]  # rows written before revisions existed
    assert type(row).model_validate(old).judge_rev == 1


def test_resume_counts_recorded_repeats(tmp_path: Path) -> None:
    path = tmp_path / "results.jsonl"
    for repeat in (1, 3):
        append_row(
            path,
            score_run(PAYMENT, make_run("payment-service", "unknown"), repeat, 0.1, VERDICT, "j"),
        )
    rows = read_rows(path)
    assert remaining_repeats(rows, "payment_latency", 5) == [2, 4, 5]
    assert remaining_repeats(rows, "payment_down", 2) == [1, 2]


def test_report_and_calibration(tmp_path: Path) -> None:
    path = tmp_path / "results.jsonl"
    wrong = VERDICT.model_copy(update={"root_cause": "wrong", "reasoning": "blamed order"})
    append_row(
        path,
        score_run(
            PAYMENT, make_run("payment-service", "downstream_failure", 1.0), 1, 0.1, VERDICT, "j"
        ),
    )
    append_row(
        path,
        score_run(
            PAYMENT, make_run("order-service", "downstream_failure", 1.0), 2, 0.1, wrong, "j"
        ),
    )
    rows = read_rows(path)
    s = report.summary(rows)
    assert s["correct"] == "50%" and s["service"] == "50%" and s["category"] == "100%"
    assert report.brier(rows) == pytest.approx(0.5)  # (0^2 + 1^2) / 2: confident and wrong
    text = report.report(tmp_path)
    assert "payment_latency | 1/2" in text and "blamed order" in text
    assert json.loads(path.read_text().splitlines()[0])["verdict"]["root_cause"] == "correct"


def test_fix_eval_scoring(tmp_path) -> None:
    """fix_resolved: right action + resolved, or no action + escalated."""
    from datetime import UTC, datetime

    from agent.store import State, Store
    from eval.fix import report, score
    from faults.scenario import load_scenarios

    by_id = {s.id: s for s in load_scenarios()}
    store = Store(tmp_path / "db")
    t0 = datetime.now(UTC)

    def incident(proposed: dict | None, state: State) -> str:
        inc = store.create_incident({"name": "X", "service": "gateway-service"})
        run = {
            "diagnosis": {"proposed_action": proposed},
            "steps": [{}, {}],
            "input_tokens": 5,
            "output_tokens": 1,
        }
        store.update_incident(inc.id, run_json=__import__("json").dumps(run))
        store.update_incident(inc.id, state=state)
        return inc.id

    restart = {"action": "restart_service", "service": "payment-service", "reason": "r"}
    ok = score(by_id["payment_down"], incident(restart, State.RESOLVED), store, t0, "m")
    assert ok.fix_resolved and ok.proposed == "restart_service(payment-service)"
    assert ok.time_to_resolve_s is not None and ok.steps == 2 and ok.tokens == 6
    unfixed = score(by_id["payment_down"], incident(restart, State.FAILED), store, t0, "m")
    assert unfixed.action_correct and not unfixed.fix_resolved
    wrong = score(by_id["db_lock"], incident(restart, State.RESOLVED), store, t0, "m")
    assert not wrong.fix_resolved  # acting on a DB lock is wrong even if alerts clear
    escalated = score(by_id["db_lock"], incident(None, State.ESCALATED), store, t0, "m")
    assert escalated.fix_resolved and escalated.proposed == "none"
    assert "2/4" in report([ok, unfixed, wrong, escalated])
