"""The checks every remediation request must pass, and the bookkeeping around it.

    allow-list -> rate limit -> approval (+ idempotency, atomically) -> execute -> record

The checks live in the SERVER, not in the agent: whoever calls the tool (our agent, a
human's MCP client, a confused LLM) gets the same answer. An LLM can't approve its own
action: approvals are rows in the store, written only by a human's decision (Slack
button or CLI), and each one approves exactly one action on one service, once.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NoReturn

import yaml
from pydantic import BaseModel, ConfigDict, Field

from agent.store import Store

Executor = Callable[[str, str], Awaitable[str]]  # (action, service) -> output text


class Denied(Exception):
    """The request was refused. The message says why (it goes back to the caller)."""


class ActionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    services: list[str]


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: dict[str, ActionPolicy]
    max_actions_per_service_per_hour: int = Field(ge=0)
    approval_ttl_minutes: float = Field(gt=0)

    def allows(self, action: str, service: str) -> bool:
        rule = self.actions.get(action)
        return rule is not None and service in rule.services


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(yaml.safe_load(path.read_text()))


class Remediator:
    def __init__(self, store: Store, policy: Policy, execute: Executor) -> None:
        self.store = store
        self.policy = policy
        self.execute = execute

    async def run(self, action: str, service: str, approval_id: str, idempotency_key: str) -> str:
        """Run `action` on `service` if allowed and approved. Raises Denied otherwise.
        Calling again with the same idempotency_key returns the first result, without
        running anything again (safe to retry after a timeout or a crash)."""
        incident = self._incident_of(approval_id)
        if not self.policy.allows(action, service):
            self._deny(incident, f"{action}({service}) is not in the allow-list", action, service)
        limit = self.policy.max_actions_per_service_per_hour
        hour_ago = datetime.now(UTC) - timedelta(hours=1)
        if self.store.actions_since(service, hour_ago) >= limit:
            why = f"rate limit: {limit} actions on {service} in the last hour"
            self._deny(incident, why, action, service)
        try:
            is_new, execution = self.store.claim_execution(
                idempotency_key, approval_id, action, service
            )
        except ValueError as e:
            self._deny(incident, str(e), action, service)
        if not is_new:
            return (
                f"Already executed with this idempotency key ({execution.status}); not "
                f"running it again. Earlier output: {execution.output or '(still running)'}"
            )
        try:
            output = await self.execute(action, service)
        except Exception as e:  # noqa: BLE001  record any failure before reporting it
            self.store.finish_execution(idempotency_key, False, f"{type(e).__name__}: {e}")
            raise
        self.store.finish_execution(idempotency_key, True, output)
        return output

    def _incident_of(self, approval_id: str) -> str | None:
        try:
            return self.store.approval(approval_id).incident_id
        except KeyError:
            return None

    def _deny(self, incident: str | None, why: str, action: str, service: str) -> NoReturn:
        self.store.audit(
            "remediation-server", "denied", incident, action=action, service=service, reason=why
        )
        raise Denied(f"Refused: {why}.")
