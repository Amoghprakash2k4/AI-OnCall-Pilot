"""What every tool shares: the context it runs in, its error type, and formatting.

A tool is an async function `(ctx, args) -> str`:
- `args` is a Pydantic model. Its JSON Schema (with Field descriptions) is what the LLM
  sees as the tool's parameters, and the LLM's arguments are validated against it.
- the function's docstring is the tool description the LLM reads to decide WHEN to
  use the tool. Docstrings here are prompts: write them for the model.
- it returns SHORT text. Every character goes into the model's context on every
  later step, so tools summarize instead of dumping raw data.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel

from agent.config import Settings

# The services the agent may ask about. A Literal becomes an enum in the JSON Schema,
# so the model can only pick a real name (and can't typo one).
ServiceName = Literal["gateway-service", "order-service", "payment-service"]
SERVICES: tuple[str, ...] = ServiceName.__args__


class ToolError(Exception):
    """A failure to report back to the model, e.g. a PromQL syntax error.

    The message is shown to the model verbatim, so make it say how to fix the call.
    """


@dataclass
class ToolContext:
    """Everything a tool needs from the outside world, passed in (easy to fake in tests)."""

    settings: Settings
    http: httpx.AsyncClient
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


ToolFunc = Callable[[ToolContext, BaseModel], Awaitable[str]]


@dataclass(frozen=True)
class Tool:
    name: str
    input_model: type[BaseModel]
    func: ToolFunc

    @property
    def description(self) -> str:
        import inspect

        return inspect.cleandoc(self.func.__doc__ or "")


# ------------------------------------------------------------------ formatting helpers


def fmt_num(value: float) -> str:
    """4 significant digits: 0.08283410 -> '0.08283', 13.636 -> '13.64'."""
    return f"{value:.4g}"


def fmt_duration(seconds: float) -> str:
    if seconds >= 1:
        return f"{seconds:.2f}s"
    return f"{seconds * 1000:.0f}ms"


def fmt_time(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%H:%M:%SZ")


def fmt_ago(ts: datetime, now: datetime) -> str:
    minutes = int((now - ts).total_seconds() // 60)
    return f"{minutes}m ago" if minutes < 120 else f"{minutes // 60}h ago"


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def labels_str(labels: dict[str, str], drop: tuple[str, ...] = ()) -> str:
    shown = {k: v for k, v in sorted(labels.items()) if k not in drop}
    return "{" + ", ".join(f'{k}="{v}"' for k, v in shown.items()) + "}"


def template_of(line: str) -> str:
    """Line with numbers/ids masked, so 'orderId=12 in 61ms' and 'orderId=13 in 59ms'
    count as the same message."""
    return re.sub(r"\b[0-9a-f]{8,}\b|\d+", "#", line)
