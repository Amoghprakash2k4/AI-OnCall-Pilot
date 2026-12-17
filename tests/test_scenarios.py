"""The scenario files themselves: they must load, and be internally consistent."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from faults.scenario import DeployAction, HttpAction, load_scenario, load_scenarios

SCENARIOS = load_scenarios()


def test_ten_scenarios_with_unique_ids() -> None:
    ids = [s.id for s in SCENARIOS]
    assert len(ids) == 10 and len(set(ids)) == 10


@pytest.mark.parametrize("s", SCENARIOS, ids=lambda s: s.id)
def test_scenario_is_consistent(s) -> None:
    assert s.inject and s.undo, "every fault must be undoable"
    known = {"gateway-service", "order-service", "payment-service", "postgres", None}
    assert set(s.expected.services) <= known
    assert s.expected.categories
    if s.alert.synthetic:
        assert s.alert.description, "a synthetic alert needs a description"
    # every deploy in inject has a matching rollback deploy of the same service in undo
    for a in s.inject:
        if isinstance(a, DeployAction):
            assert any(
                isinstance(u, DeployAction) and u.service == a.service and u.reset for u in s.undo
            )


def test_json_alias_and_unknown_fields(tmp_path: Path) -> None:
    (s,) = load_scenarios(ids=["payment_latency"])
    assert isinstance(s.inject[0], HttpAction) and s.inject[0].json_body == {
        "delayMs": 1500,
        "failureRate": 0.0,
    }
    bad = tmp_path / "bad.yaml"
    bad.write_text(Path("faults/scenarios/01_payment_latency.yaml").read_text() + "typo: 1\n")
    with pytest.raises(ValidationError):
        load_scenario(bad)


def test_unknown_scenario_id() -> None:
    with pytest.raises(ValueError, match="unknown scenario"):
        load_scenarios(ids=["nope"])
