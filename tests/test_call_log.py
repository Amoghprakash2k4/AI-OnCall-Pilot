import json
from pathlib import Path

import pytest

from agent.llm.base import Message
from agent.llm.call_log import LoggingLLMClient
from agent.llm.errors import LLMServerError
from agent.llm.fake import FakeLLMClient


async def test_logs_success_and_failure(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "calls.jsonl"
    client = LoggingLLMClient(FakeLLMClient(["hello", LLMServerError("boom")]), path)

    await client.generate("be brief", [Message.user("hi")], temperature=0.1)
    with pytest.raises(LLMServerError):
        await client.generate("be brief", [Message.user("again")])

    first, second = (json.loads(line) for line in path.read_text().splitlines())
    assert first["system"] == "be brief"
    assert first["messages"] == [{"role": "user", "content": "hi"}]
    assert first["response"] == "hello"
    assert first["input_tokens"] == 100 and first["output_tokens"] == 50
    assert "latency_ms" in first
    assert second["error"].startswith("LLMServerError")
