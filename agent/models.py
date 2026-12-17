"""Domain models: what goes into an investigation (Alert) and what comes out (Diagnosis).

Diagnosis doubles as the *output contract* for the LLM: its JSON Schema is sent to the
model, and the model's reply is validated against it. The Field descriptions below
are part of that schema, so the model reads them. Write them as instructions.
"""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class Category(StrEnum):
    """Root-cause categories. Exact-match scored in the eval (Milestone 4).
    Defined by the MECHANISM of the fault, not by what triggered it: see CATEGORY_GUIDE."""

    BAD_DEPLOY = "bad_deploy"
    DB_SLOW = "db_slow"
    DOWNSTREAM_FAILURE = "downstream_failure"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    CONFIG_ERROR = "config_error"
    UNKNOWN = "unknown"


# One definition shared by every prompt (diagnose_v1, the agent, the eval judge), so the
# model and the scorer agree on what each category means. Categories describe HOW things
# broke. A deploy is often the trigger, so "a deploy happened" alone does not decide it.
CATEGORY_GUIDE = """\
- bad_deploy: newly deployed CODE is broken (new exceptions or regressions that appear \
with a new version, and the fix is a rollback). Not for a deploy that only changed settings.
- config_error: a SETTING has a wrong value (URL, port, timeout, credential, flag), \
whether it arrived with a deploy or was changed live. Requests fail or misbehave because \
of that value.
- db_slow: the database itself is slow (slow queries, locks, statement timeouts).
- downstream_failure: a called service or dependency is slow, down or erroring because \
of a problem inside it. root_cause_service is that dependency, not the caller.
- resource_exhaustion: a service runs out of memory, CPU, threads or connection-pool \
capacity (leak, hot loop, pool too small for the load).
- unknown: the evidence does not clearly support one of the above, or there is no real \
problem (e.g. alarming-looking logs without user-facing impact)."""


class FixRisk(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Alert(BaseModel):
    """A fired alert, as Alertmanager would describe it."""

    name: str = Field(examples=["HighLatency"])
    service: str = Field(examples=["order-service"])
    severity: Severity
    started_at: datetime
    description: str


# Actions the remediation server can run (mcp_servers/remediation). The model may only
# PROPOSE one; a human approves it and the server checks the approval before acting.
RemediationAction = Literal["rollback_deploy", "restart_service"]
RemediableService = Literal["gateway-service", "order-service", "payment-service"]


class ProposedAction(BaseModel):
    """One remediation the agent proposes, for a human to approve or reject."""

    model_config = ConfigDict(extra="forbid")

    action: RemediationAction = Field(
        description="rollback_deploy: undo the most recent deploy of the service (code or "
        "config). restart_service: restart the service's process."
    )
    service: RemediableService
    reason: str = Field(min_length=1, description="One sentence: why this fixes the root cause.")


class Diagnosis(BaseModel):
    """The agent's answer. Also the JSON shape the model must reply with."""

    # Reject unknown keys: a model that invents fields is not following the format.
    model_config = ConfigDict(extra="forbid")

    root_cause: str = Field(
        min_length=1,
        description="One or two sentences: what broke, in which service, and why.",
    )
    root_cause_service: str | None = Field(
        default=None,
        description="The service (or dependency, e.g. 'postgres') where the fault "
        "originates, which is often not the service that fired the alert. null if unknown.",
    )
    category: Category = Field(
        description="Pick 'unknown' if the evidence does not clearly support one category."
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="0.0-1.0. Above 0.8 only if several evidence lines agree. "
        "At most 0.3 when category is 'unknown'.",
    )
    evidence: list[str] = Field(
        description="Facts that support the root cause, each citing its source: a log "
        "line number like '[7]', an alert field, or the tool call it came from.",
    )
    suggested_fix: str = Field(
        description="The concrete next action. If the cause is unknown, what data to collect."
    )
    fix_risk: FixRisk = Field(
        description="low = safe and easily reversed (e.g. rollback, restart); "
        "medium = changes behaviour or capacity; high = could cause data loss or outage."
    )
    proposed_action: ProposedAction | None = Field(
        default=None,
        description="The one allowed action that would fix the root cause, or null if none "
        "of them would (e.g. a database problem, or no real incident): a human must act.",
    )
