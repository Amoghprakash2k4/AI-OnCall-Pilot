import json
from pathlib import Path

import pytest

from agent.diagnose_v1 import (
    SYSTEM_PROMPT,
    DiagnosisError,
    build_user_message,
    load_example,
    parse_diagnosis,
    run_diagnosis,
)
from agent.llm.fake import FakeLLMClient
from agent.models import Alert, Category, Diagnosis

GOOD = json.dumps(
    {
        "root_cause": "Long UPDATE holds a lock on orders",
        "category": "db_slow",
        "confidence": 0.85,
        "evidence": ["[3] slow UPDATE", "[6] lock wait"],
        "suggested_fix": "Cancel the report job query",
        "fix_risk": "low",
    }
)
LOGS = ["line one", "line two"]


async def test_valid_reply_first_try(alert: Alert) -> None:
    llm = FakeLLMClient([GOOD])
    result = await run_diagnosis(alert, LOGS, llm)
    assert result.diagnosis.category is Category.DB_SLOW
    assert result.attempts == 1
    call = llm.calls[0]
    assert call.system == SYSTEM_PROMPT
    assert call.response_schema is Diagnosis
    assert call.temperature == pytest.approx(0.1)


async def test_invalid_reply_is_repaired_with_error_shown(alert: Alert) -> None:
    bad = GOOD.replace("0.85", "1.7")  # confidence out of range
    llm = FakeLLMClient([bad, GOOD])
    result = await run_diagnosis(alert, LOGS, llm)
    assert result.attempts == 2
    assert result.input_tokens == 200  # both calls counted
    repair = llm.calls[1].messages
    assert [m.role for m in repair] == ["user", "assistant", "user"]
    assert repair[1].content == bad  # the model sees its own bad reply
    assert "confidence" in repair[2].content  # ...and which field was wrong


async def test_gives_up_after_second_invalid_reply(alert: Alert) -> None:
    llm = FakeLLMClient(["not json", "still not json"])
    with pytest.raises(DiagnosisError, match="invalid Diagnosis twice"):
        await run_diagnosis(alert, LOGS, llm)
    assert len(llm.calls) == 2  # exactly one retry, no infinite loop


def test_parse_strips_markdown_fences() -> None:
    assert parse_diagnosis(f"```json\n{GOOD}\n```").confidence == 0.85


def test_user_message_numbers_lines_and_includes_schema(alert: Alert) -> None:
    msg = build_user_message(alert, ["first", "second"])
    assert "[1] first" in msg and "[2] second" in msg
    assert '"root_cause"' in msg  # schema present: needed for providers without native schemas
    assert "HighLatency" in msg


def test_user_message_caps_lines_and_length(alert: Alert) -> None:
    msg = build_user_message(alert, [f"l{i} " + "x" * 2000 for i in range(500)])
    assert "[200]" in msg and "[201]" not in msg
    assert "l499" in msg  # keeps the most recent lines
    assert "x" * 501 not in msg


@pytest.mark.parametrize("path", sorted(Path("examples").glob("*.json")))
def test_examples_are_valid(path: Path) -> None:
    alert, lines, expected = load_example(path)
    assert len(lines) == 20
    assert expected["category"] in {c.value for c in Category}
