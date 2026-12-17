"""Domain models: what goes into an investigation (Alert) and what comes out (Diagnosis).

Diagnosis doubles as the *output contract* for the LLM: its JSON Schema is sent to the
model, and the model's reply is validated against it. The Field descriptions below
are part of that schema, so the model reads them. Write them as instructions.
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class Category(StrEnum):
    """Root-cause categories. Exact-match scored in the eval (Milestone 4)."""

    BAD_DEPLOY = "bad_deploy"
    DB_SLOW = "db_slow"
    DOWNSTREAM_FAILURE = "downstream_failure"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    CONFIG_ERROR = "config_error"
    UNKNOWN = "unknown"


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
