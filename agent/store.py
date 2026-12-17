"""SQLite storage for incidents, approvals, the audit log and idempotency keys.

Why a database at all: an incident outlives one process. The investigation must survive
a crash (checkpoints), a human may approve minutes later from Slack (approvals), the
remediation server runs in another process and must see that approval, and every action
must leave a record (audit). SQLite is a file, needs no server, and with WAL mode
("write-ahead log") several processes can read while one writes.

Tables:
    incidents   one row per incident: state machine position + checkpointed agent run
    approvals   one row per proposed action: pending -> approved/rejected -> used
    executions  one row per remediation idempotency key: run each request at most once
    audit       append-only log of everything that happened, by whom

All methods are synchronous and short (well under a millisecond); calling them from
async code is fine at this scale.
"""

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id          TEXT PRIMARY KEY,
    state       TEXT NOT NULL,
    alert_json  TEXT NOT NULL,
    related     TEXT NOT NULL DEFAULT '[]',  -- other alerts grouped into this incident
    run_json    TEXT,                        -- checkpoint: the agent's RunRecord so far
    approval_id TEXT,
    outcome     TEXT,                        -- human-readable result of the last stage
    rca_path    TEXT,
    slack_ts    TEXT,                        -- Slack thread of this incident
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id           TEXT PRIMARY KEY,
    incident_id  TEXT NOT NULL,
    action       TEXT NOT NULL,
    service      TEXT NOT NULL,
    reason       TEXT NOT NULL,
    status       TEXT NOT NULL,              -- pending | approved | rejected | used
    requested_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    decided_at   TEXT,
    decided_by   TEXT
);
CREATE TABLE IF NOT EXISTS executions (
    idempotency_key TEXT PRIMARY KEY,
    approval_id     TEXT NOT NULL,
    action          TEXT NOT NULL,
    service         TEXT NOT NULL,
    status          TEXT NOT NULL,           -- running | succeeded | failed
    output          TEXT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,               -- agent | remediation-server | <human id>
    event       TEXT NOT NULL,
    incident_id TEXT,
    details     TEXT NOT NULL DEFAULT '{}'
);
"""


class State(StrEnum):
    """Where an incident is. Terminal states: RESOLVED, ESCALATED, FAILED."""

    INVESTIGATING = "investigating"
    AWAITING_APPROVAL = "awaiting_approval"
    REMEDIATING = "remediating"
    VERIFYING = "verifying"
    RESOLVED = "resolved"  # action ran and the alert cleared
    ESCALATED = "escalated"  # needs a human: no safe action, rejected, or expired
    FAILED = "failed"  # action ran (or errored) but the alert did not clear


TERMINAL = {State.RESOLVED, State.ESCALATED, State.FAILED}


class Incident(BaseModel):
    id: str
    state: State
    alert: dict[str, Any]
    related: list[dict[str, Any]]
    run: dict[str, Any] | None
    approval_id: str | None
    outcome: str | None
    rca_path: str | None
    slack_ts: str | None
    created_at: datetime
    updated_at: datetime


class Approval(BaseModel):
    id: str
    incident_id: str
    action: str
    service: str
    reason: str
    status: str
    requested_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    decided_by: str | None


class Execution(BaseModel):
    idempotency_key: str
    approval_id: str
    action: str
    service: str
    status: str
    output: str | None
    started_at: datetime
    finished_at: datetime | None


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Setup outside a transaction: journal_mode can't change inside one, and
        # executescript() commits on its own.
        db = sqlite3.connect(path, timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
            db.executescript(SCHEMA)
        finally:
            db.close()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """One short connection per operation; commits on success, rolls back on error.
        timeout=10: wait up to 10 s for another process's write lock instead of failing."""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")  # take the write lock now: no lost updates
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    # ------------------------------------------------------------------ audit

    def audit(self, actor: str, event: str, incident_id: str | None = None, **details) -> None:
        with self._conn() as db:
            self._audit(db, actor, event, incident_id, details)

    @staticmethod
    def _audit(db, actor: str, event: str, incident_id: str | None, details: dict) -> None:
        db.execute(
            "INSERT INTO audit (ts, actor, event, incident_id, details) VALUES (?,?,?,?,?)",
            (_iso(_now()), actor, event, incident_id, json.dumps(details, default=str)),
        )

    def audit_log(self, incident_id: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as db:
            rows = db.execute(
                "SELECT * FROM audit WHERE ?1 IS NULL OR incident_id = ?1 ORDER BY id",
                (incident_id,),
            ).fetchall()
        return [{**dict(r), "details": json.loads(r["details"])} for r in rows]

    # ------------------------------------------------------------------ incidents

    def create_incident(self, alert: dict[str, Any]) -> Incident:
        now = _iso(_now())
        incident_id = _now().strftime("INC-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        with self._conn() as db:
            db.execute(
                "INSERT INTO incidents (id, state, alert_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?)",
                (incident_id, State.INVESTIGATING, json.dumps(alert, default=str), now, now),
            )
            self._audit(db, "agent", "incident_opened", incident_id, {"alert": alert})
        return self.incident(incident_id)

    def incident(self, incident_id: str) -> Incident:
        with self._conn() as db:
            row = db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            raise KeyError(f"no incident {incident_id}")
        return _incident(row)

    def open_incidents(self) -> list[Incident]:
        terminal = tuple(s.value for s in TERMINAL)
        with self._conn() as db:
            rows = db.execute(
                f"SELECT * FROM incidents WHERE state NOT IN ({','.join('?' * len(terminal))}) "
                "ORDER BY created_at",
                terminal,
            ).fetchall()
        return [_incident(r) for r in rows]

    def recent_incidents(self, limit: int = 20) -> list[Incident]:
        with self._conn() as db:
            rows = db.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_incident(r) for r in rows]

    def update_incident(self, incident_id: str, **fields: Any) -> Incident:
        """Set columns. `state` changes are also written to the audit log."""
        allowed = {"state", "run_json", "approval_id", "outcome", "rca_path", "slack_ts", "related"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update {bad}")
        with self._conn() as db:
            if "state" in fields:
                old = db.execute(
                    "SELECT state FROM incidents WHERE id = ?", (incident_id,)
                ).fetchone()["state"]
                if old != fields["state"]:
                    self._audit(
                        db,
                        "agent",
                        "state_changed",
                        incident_id,
                        {"from": old, "to": fields["state"], "outcome": fields.get("outcome")},
                    )
            sets = ", ".join(f"{k} = ?" for k in fields)
            db.execute(
                f"UPDATE incidents SET {sets}, updated_at = ? WHERE id = ?",
                (*fields.values(), _iso(_now()), incident_id),
            )
        return self.incident(incident_id)

    def checkpoint(self, incident_id: str, run: BaseModel) -> None:
        """Save the agent's run so far (called after every step)."""
        with self._conn() as db:
            db.execute(
                "UPDATE incidents SET run_json = ?, updated_at = ? WHERE id = ?",
                (run.model_dump_json(), _iso(_now()), incident_id),
            )

    # ------------------------------------------------------------------ approvals

    def request_approval(
        self, incident_id: str, action: str, service: str, reason: str, ttl_minutes: float
    ) -> Approval:
        now = _now()
        approval_id = "APR-" + uuid.uuid4().hex[:10]
        with self._conn() as db:
            db.execute(
                "INSERT INTO approvals (id, incident_id, action, service, reason, status, "
                "requested_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    approval_id,
                    incident_id,
                    action,
                    service,
                    reason,
                    "pending",
                    _iso(now),
                    _iso(now + timedelta(minutes=ttl_minutes)),
                ),
            )
            self._audit(
                db,
                "agent",
                "approval_requested",
                incident_id,
                {
                    "approval_id": approval_id,
                    "action": action,
                    "service": service,
                    "reason": reason,
                },
            )
        return self.approval(approval_id)

    def approval(self, approval_id: str) -> Approval:
        with self._conn() as db:
            row = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if row is None:
            raise KeyError(f"no approval {approval_id}")
        return Approval.model_validate(dict(row))

    def decide(self, approval_id: str, approved: bool, by: str) -> Approval:
        """A human's decision. Only a pending, unexpired approval can be decided, once."""
        now = _now()
        with self._conn() as db:
            row = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            if row is None:
                raise KeyError(f"no approval {approval_id}")
            if row["status"] != "pending":
                raise ValueError(f"{approval_id} is already {row['status']}")
            if datetime.fromisoformat(row["expires_at"]) < now:
                raise ValueError(f"{approval_id} expired at {row['expires_at']}")
            status = "approved" if approved else "rejected"
            db.execute(
                "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
                (status, _iso(now), by, approval_id),
            )
            self._audit(
                db,
                by,
                f"approval_{status}",
                row["incident_id"],
                {"approval_id": approval_id, "action": row["action"], "service": row["service"]},
            )
        return self.approval(approval_id)

    # ------------------------------------------------------------------ executions

    def claim_execution(
        self, key: str, approval_id: str, action: str, service: str
    ) -> tuple[bool, Execution]:
        """Atomically: if `key` is new, mark the approval used and record a running
        execution -> (True, execution). If the key exists -> (False, the earlier one).
        Raises ValueError if the approval is not approved / expired / for another action."""
        now = _now()
        with self._conn() as db:
            existing = db.execute(
                "SELECT * FROM executions WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                if (existing["action"], existing["service"]) != (action, service):
                    raise ValueError(f"idempotency key {key} was used for another action")
                return False, Execution.model_validate(dict(existing))
            row = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            if row is None:
                raise ValueError(f"no approval {approval_id}")
            if (row["action"], row["service"]) != (action, service):
                raise ValueError(
                    f"{approval_id} approves {row['action']}({row['service']}), "
                    f"not {action}({service})"
                )
            if row["status"] != "approved":
                raise ValueError(f"{approval_id} is {row['status']}, not approved")
            if datetime.fromisoformat(row["expires_at"]) < now:
                raise ValueError(f"{approval_id} expired at {row['expires_at']}")
            db.execute("UPDATE approvals SET status = 'used' WHERE id = ?", (approval_id,))
            db.execute(
                "INSERT INTO executions (idempotency_key, approval_id, action, service, status, "
                "started_at) VALUES (?,?,?,?,?,?)",
                (key, approval_id, action, service, "running", _iso(now)),
            )
            self._audit(
                db,
                "remediation-server",
                "execution_started",
                row["incident_id"],
                {
                    "approval_id": approval_id,
                    "action": action,
                    "service": service,
                    "idempotency_key": key,
                },
            )
            created = db.execute(
                "SELECT * FROM executions WHERE idempotency_key = ?", (key,)
            ).fetchone()
        return True, Execution.model_validate(dict(created))

    def finish_execution(self, key: str, ok: bool, output: str) -> Execution:
        with self._conn() as db:
            db.execute(
                "UPDATE executions SET status = ?, output = ?, finished_at = ? "
                "WHERE idempotency_key = ?",
                ("succeeded" if ok else "failed", output, _iso(_now()), key),
            )
            row = db.execute(
                "SELECT e.*, a.incident_id FROM executions e JOIN approvals a "
                "ON a.id = e.approval_id WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
            self._audit(
                db,
                "remediation-server",
                "execution_succeeded" if ok else "execution_failed",
                row["incident_id"],
                {"idempotency_key": key, "output": output[:2000]},
            )
        data = dict(row)  # sqlite3.Row -> dict of column: value
        data.pop("incident_id")
        return Execution.model_validate(data)

    def actions_since(self, service: str, since: datetime) -> int:
        """Executions against `service` since `since` (for the rate limit)."""
        with self._conn() as db:
            (n,) = db.execute(
                "SELECT COUNT(*) FROM executions WHERE service = ? AND started_at >= ?",
                (service, _iso(since)),
            ).fetchone()
        return n


def _incident(row: sqlite3.Row) -> Incident:
    return Incident(
        id=row["id"],
        state=State(row["state"]),
        alert=json.loads(row["alert_json"]),
        related=json.loads(row["related"]),
        run=json.loads(row["run_json"]) if row["run_json"] else None,
        approval_id=row["approval_id"],
        outcome=row["outcome"],
        rca_path=row["rca_path"],
        slack_ts=row["slack_ts"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
