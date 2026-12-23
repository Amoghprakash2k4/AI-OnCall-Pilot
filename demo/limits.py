"""Who may start a live run, and how often.

Every live run spends LLM quota (~6-12 calls) and takes over the one shared demo stack for
a few minutes, so a run needs: the access code, a free stack, the daily cap not reached,
the visitor's own daily cap not reached, and the cooldown since the last run passed.

Usage is counted per UTC day in a small JSON file, so a restart of the server doesn't
reset the caps. Visitors are counted by a hash of their IP address: we never store IPs.
"""

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


def code_matches(given: str | None, expected: str) -> bool:
    """Constant-time comparison, so response timing doesn't leak the code."""
    return given is not None and hmac.compare_digest(given.encode(), expected.encode())


def visitor_key(ip: str) -> str:
    return hashlib.sha256(ip.encode()).hexdigest()[:16]


@dataclass
class Usage:
    path: Path
    daily_runs: int
    runs_per_visitor: int
    cooldown_seconds: float
    last_finished: float | None = None  # time.monotonic() when the last run ended
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))  # tests replace it

    def _today(self) -> str:
        return self.now().date().isoformat()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        if data.get("date") != self._today():  # a new day: counters start again
            data = {"date": self._today(), "total": 0, "by_visitor": {}}
        return data

    def runs_left(self) -> int:
        return max(0, self.daily_runs - self._load()["total"])

    def refusal(self, visitor: str) -> str | None:
        """Why this visitor can't start a run now, or None if they can."""
        data = self._load()
        if data["total"] >= self.daily_runs:
            return "Today's live runs are used up (they reset at 00:00 UTC). Watch a replay."
        if data["by_visitor"].get(visitor, 0) >= self.runs_per_visitor:
            return f"You've used your {self.runs_per_visitor} live runs for today. Watch a replay."
        if self.last_finished is not None:
            wait = self.cooldown_seconds - (time.monotonic() - self.last_finished)
            if wait > 0:
                return f"The system is settling after the last run; try again in {wait:.0f}s."
        return None

    def record(self, visitor: str) -> None:
        data = self._load()
        data["total"] += 1
        data["by_visitor"][visitor] = data["by_visitor"].get(visitor, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data))

    def finished(self) -> None:
        self.last_finished = time.monotonic()
