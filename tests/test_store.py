"""SQLite store: approval lifecycle, idempotent executions, audit trail."""

from pathlib import Path

import pytest

from agent.store import State, Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "oncall.db")


def new_incident(store: Store) -> str:
    return store.create_incident(
        {
            "name": "HighErrorRate",
            "service": "gateway-service",
            "started_at": "2026-12-17T10:00:00Z",
        }
    ).id


def test_approval_can_be_decided_once(store: Store) -> None:
    inc = new_incident(store)
    a = store.request_approval(inc, "restart_service", "payment-service", "down", 15)
    assert a.status == "pending"
    assert store.decide(a.id, True, by="amogh").status == "approved"
    with pytest.raises(ValueError, match="already approved"):
        store.decide(a.id, False, by="someone-else")


def test_expired_approval_cannot_be_decided(store: Store) -> None:
    a = store.request_approval(
        new_incident(store), "restart_service", "payment-service", "x", ttl_minutes=-1
    )
    with pytest.raises(ValueError, match="expired"):
        store.decide(a.id, True, by="amogh")


def test_execution_needs_a_matching_approved_approval(store: Store) -> None:
    inc = new_incident(store)
    a = store.request_approval(inc, "restart_service", "payment-service", "x", 15)
    with pytest.raises(ValueError, match="pending, not approved"):
        store.claim_execution("k-1", a.id, "restart_service", "payment-service")
    store.decide(a.id, True, by="amogh")
    with pytest.raises(ValueError, match="not rollback_deploy"):
        store.claim_execution("k-1", a.id, "rollback_deploy", "payment-service")
    with pytest.raises(ValueError, match="not restart_service\\(order-service\\)"):
        store.claim_execution("k-1", a.id, "restart_service", "order-service")


def test_execution_is_idempotent_and_uses_up_the_approval(store: Store) -> None:
    inc = new_incident(store)
    a = store.request_approval(inc, "restart_service", "payment-service", "x", 15)
    store.decide(a.id, True, by="amogh")
    is_new, first = store.claim_execution("k-1", a.id, "restart_service", "payment-service")
    assert is_new and first.status == "running"
    store.finish_execution("k-1", True, "restarted")
    again, same = store.claim_execution("k-1", a.id, "restart_service", "payment-service")
    assert not again and same.status == "succeeded" and same.output == "restarted"
    with pytest.raises(ValueError, match="is used"):  # a new key can't reuse the approval
        store.claim_execution("k-2", a.id, "restart_service", "payment-service")
    with pytest.raises(ValueError, match="used for another action"):
        store.claim_execution("k-1", a.id, "rollback_deploy", "payment-service")


def test_audit_trail_records_who_did_what(store: Store) -> None:
    inc = new_incident(store)
    a = store.request_approval(inc, "restart_service", "payment-service", "x", 15)
    store.decide(a.id, True, by="amogh")
    store.update_incident(inc, state=State.REMEDIATING)
    events = [(e["actor"], e["event"]) for e in store.audit_log(inc)]
    assert events == [
        ("agent", "incident_opened"),
        ("agent", "approval_requested"),
        ("amogh", "approval_approved"),
        ("agent", "state_changed"),
    ]


def test_open_incidents_excludes_terminal_ones(store: Store) -> None:
    a, b = new_incident(store), new_incident(store)
    store.update_incident(a, state=State.RESOLVED)
    assert [i.id for i in store.open_incidents()] == [b]
