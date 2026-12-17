"""Fault scenarios: what to break, how to undo it, which alert to expect, and the right answer.

One YAML file per scenario in faults/scenarios/. Loaded into these Pydantic models, so a
typo in a scenario file fails loudly at load time, not halfway through an eval.
"""

from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from agent.models import Category, Severity

SCENARIOS_DIR = Path("faults/scenarios")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HttpAction(_Strict):
    """Call a service's fault-injection endpoint (live change, not a deploy)."""

    kind: Literal["http"]
    method: Literal["GET", "PUT", "POST", "DELETE"]
    url: str
    json_body: dict[str, Any] | None = Field(default=None, alias="json")


class DeployAction(_Strict):
    """scripts/deploy.py: restart a service with a version and config, recorded in history."""

    kind: Literal["deploy"]
    service: str
    version: str
    config: dict[str, str] = Field(default_factory=dict)
    reset: bool = False


class DockerAction(_Strict):
    """docker compose stop/start a service (a crash / recovery)."""

    kind: Literal["docker"]
    command: Literal["stop", "start"]
    service: str


class CommandAction(_Strict):
    """Run a fixed command (no shell), e.g. `docker exec` into Postgres."""

    kind: Literal["command"]
    args: list[str] = Field(min_length=1)


class WaitAction(_Strict):
    kind: Literal["wait"]
    seconds: float = Field(gt=0, le=600)


Action = Annotated[
    HttpAction | DeployAction | DockerAction | CommandAction | WaitAction,
    Field(discriminator="kind"),
]


class AlertSpec(_Strict):
    """The alert the fault should cause. synthetic=True: not a Prometheus alert; the
    runner builds it from `description` (for faults Prometheus has no rule for)."""

    name: str
    service: str
    synthetic: bool = False
    severity: Severity = Severity.CRITICAL
    description: str | None = None
    timeout_seconds: int = 300


class Expected(_Strict):
    """Ground truth. Lists hold every answer we accept (None = "no service")."""

    services: list[str | None]
    categories: list[Category]
    root_cause: str  # for the LLM judge
    fix: str  # for the LLM judge
    # For the fix_resolved eval (M6): remediations that fix it, as "action(service)",
    # or "none" when the right move is to escalate to a human without acting.
    actions: list[str] = Field(default_factory=lambda: ["none"])


class Scenario(_Strict):
    id: str
    title: str
    description: str
    inject: list[Action]
    undo: list[Action]
    alert: AlertSpec
    expected: Expected


def load_scenario(path: Path) -> Scenario:
    return Scenario.model_validate(yaml.safe_load(path.read_text()))


def load_scenarios(directory: Path = SCENARIOS_DIR, ids: list[str] | None = None) -> list[Scenario]:
    """All scenarios in file-name order, optionally only the given ids (in that order)."""
    scenarios = [load_scenario(p) for p in sorted(directory.glob("*.yaml"))]
    if not ids:
        return scenarios
    by_id = {s.id: s for s in scenarios}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise ValueError(f"unknown scenario(s) {unknown}; known: {sorted(by_id)}")
    return [by_id[i] for i in ids]
