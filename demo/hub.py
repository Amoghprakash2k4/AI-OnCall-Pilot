"""Fan-out of live-run events to every open browser tab.

One live run at a time, many viewers: the visitor who started it and anyone else who
opens the page. Each event is a small dict ({"type": "step", ...}). The hub keeps every
event of the current run, so a tab that opens halfway through first gets the events it
missed, then the new ones as they happen.

The browser receives them with Server-Sent Events (SSE): one long HTTP response where
the server writes `data: <json>\\n\\n` per event. Simpler than WebSockets, because the
browser only listens, and EventSource reconnects by itself if the connection drops.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

MAX_QUEUE = 500  # a tab that stops reading is dropped instead of growing memory forever


class Hub:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._subscribers: set[asyncio.Queue] = set()
        self._started = time.monotonic()

    def new_run(self) -> None:
        """Forget the previous run's events; the next events belong to a new run."""
        self.events = []
        self._started = time.monotonic()

    def publish(self, type_: str, **data: Any) -> dict[str, Any]:
        event = {"type": type_, "t": round(time.monotonic() - self._started, 1), **data}
        self.events.append(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)
        return event

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        """Every event of the current run so far, then each new one as it is published."""
        queue: asyncio.Queue = asyncio.Queue(MAX_QUEUE)
        backlog = list(self.events)
        self._subscribers.add(queue)
        try:
            for event in backlog:
                yield event
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)

    @property
    def viewers(self) -> int:
        return len(self._subscribers)
