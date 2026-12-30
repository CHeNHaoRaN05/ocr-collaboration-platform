"""Adjustment notes are metadata of an audited change, never quota policy."""
import pytest
from sqlalchemy import select

from backend.models import AuditLog, User
from .conftest import auth, register


@pytest.fixture
def policy(env):
    _, app, client = env
    admin = auth(register(client, "manager@example.com"))
    member = auth(register(client, "member@example.com"))
    with app.state.sessions.begin() as db:
        manager = db.scalar(select(User).where(User.email == "manager@example.com"))
        manager.role = "admin"
        member_id = db.scalar(select(User.id).where(User.email == "member@example.com"))

    def changes():
        with app.state.sessions() as db:
            return db.scalars(select(AuditLog.detail).where(
                AuditLog.action == "quota_changed",
                AuditLog.actor_id == manager.id,
                AuditLog.resource_id == member_id,
            )).all()

    return client, admin, member, f"/api/v1/quota/users/{member_id}", changes


DEFAULTS = {"monthly_pages": None, "storage_bytes": None}
LIMITS = {"monthly_pages": 300, "storage_bytes": 0}


def test_note_does_not_leak_into_policy_or_create_duplicate_events(policy):
    client, admin, _, url, changes = policy
    for note in ("  批量识别  ", "重复请求", None):
        result = client.put(url, headers=admin, json={**LIMITS, "reason": note})
        assert result.status_code == 200
        assert result.json()["overrides"] == LIMITS
        assert "reason" not in result.json()
    assert changes() == [{"before": DEFAULTS, "after": LIMITS, "reason": "批量识别"}]
    assert client.get(url, headers=admin).json()["overrides"] == LIMITS

    note = "恢复" * 100
    restored = client.put(url, headers=admin, json={**DEFAULTS, "reason": note})
    assert restored.json()["overrides"] == DEFAULTS
    assert {"before": LIMITS, "after": DEFAULTS, "reason": note} in changes()
    assert len(changes()) == 2


def test_invalid_or_unauthorized_notes_cannot_change_limits(policy):
    client, admin, member, url, changes = policy
    assert client.put(url, headers=member, json={**LIMITS, "reason": "申请"}).status_code == 403
    for invalid in ("字" * 201, True, 42, {}):
        assert client.put(url, headers=admin, json={**LIMITS, "reason": invalid}).status_code == 422
    assert client.get(url, headers=admin).json()["overrides"] == DEFAULTS
    assert changes() == []


def test_legacy_and_blank_notes(policy):
    client, admin, _, url, changes = policy
    for body in (LIMITS, {**DEFAULTS, "reason": "  "}, {**LIMITS, "reason": None}):
        assert client.put(url, headers=admin, json=body).status_code == 200
    events = changes()
    assert len(events) == 3
    assert all(event["reason"] is None for event in events)
