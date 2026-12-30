"""Real MySQL 8 checks for V3 host authorization and multi-level OCR billing."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import secrets
from threading import Barrier
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select, text

from backend.core.config import Settings
from backend.main import create_app
from backend.models import QuotaLedger, User
from ocr_service.db import File as Mirror, Job, Page
from ocr_service.queue import claim, complete_attempt, save_page
from .test_mysql_integration import mysql  # noqa: F401 — unique test schema per case

pytestmark = pytest.mark.mysql
API = "/api/v1"


def _account(client, username):
    account = client.post(f"{API}/auth/register", json={
        "email": username + "@example.com", "password": secrets.token_hex(12) + "A1",
    })
    assert account.status_code == 201
    headers = {"Authorization": "Bearer " + account.json()["access_token"]}
    me = client.get(f"{API}/auth/me", headers=headers)
    assert me.status_code == 200
    return SimpleNamespace(id=me.json()["id"], email=me.json()["email"], headers=headers)


@pytest.fixture
def host(mysql, tmp_path):
    settings = Settings(
        _env_file=None,
        database_url=mysql.engine.url.render_as_string(hide_password=False),
        storage_dir=tmp_path / "files",
        jwt_secret=secrets.token_hex(32),
        redis_url="",
        ocr_enabled=True,
    )
    app = create_app(settings)
    assert app.state.ocr_mounted
    with TestClient(app) as client:
        admin = _account(client, "operator")
        owner = _account(client, "owner")
        member = _account(client, "member")
        with mysql.sessions.begin() as session:
            session.get(User, admin.id).role = "admin"
        yield SimpleNamespace(app=app, client=client, admin=admin, owner=owner, member=member,
                              sessions=mysql.sessions)


def _upload(client, user, number=1):
    buf = BytesIO()
    Image.new("RGB", (12, 14), "white").save(buf, format="PNG")
    return client.post(f"{API}/files", headers=user.headers,
                       files={"file": (f"document-{number}.png", buf.getvalue(), "image/png")})


def _enqueue(client, user, file_id):
    return client.post(f"{API}/ocr/jobs", headers=user.headers, json={"file_id": file_id})


def _personal(host, user):
    usage = host.client.get(f"{API}/quota", headers=user.headers)
    assert usage.status_code == 200
    return usage.json()["pages_reserved"], usage.json()["pages_used"]


def _check_race(host, entries, slots):
    """Only accepted requests may leave jobs, new generations or reservations behind."""
    barrier = Barrier(len(entries))

    def enqueue(entry):
        barrier.wait(timeout=30)
        return _enqueue(host.client, *entry)

    with ThreadPoolExecutor(max_workers=len(entries)) as pool:
        responses = list(pool.map(enqueue, entries))
    codes = [response.status_code for response in responses]
    assert sorted(codes) == [202] * slots + [429] * (len(entries) - slots), codes
    accepted = {entry[1]: r.json()["id"] for entry, r in zip(entries, responses) if r.status_code == 202}
    with host.sessions() as session:
        assert session.scalar(select(func.count(Job.id))) == slots
        assert session.scalar(select(func.count(Page.id))) == slots
        assert set(session.scalars(select(QuotaLedger.ref_id).where(
            QuotaLedger.reason == "reserve"))) == set(accepted.values())
        for _, file_id in entries:
            mirror = session.get(Mirror, file_id)
            assert mirror.active_job_id == accepted.get(file_id)
            assert mirror.generation == int(file_id in accepted)
    return accepted



def test_mysql_concurrent_host_personal_limits(host):
    """Competing requests for separate files must share the same owner quota."""
    response = host.client.put(
        f"{API}/quota/users/{host.owner.id}", headers=host.admin.headers,
        json={"monthly_pages": 2, "storage_bytes": None, "reason": "personal concurrency test"},
    )
    assert response.status_code == 200, response.text
    files = [_upload(host.client, host.owner, i).json()["id"] for i in range(5)]
    jobs = _check_race(host, [(host.owner, f) for f in files], slots=2)
    assert _personal(host, host.owner) == (2, 0)
    for job in jobs.values():
        cancelled = host.client.post(f"{API}/ocr/jobs/{job}/cancel", headers=host.owner.headers)
        assert cancelled.status_code == 200, cancelled.text
    assert _personal(host, host.owner) == (0, 0)
    rejected = next(f for f in files if f not in jobs)
    assert _enqueue(host.client, host.owner, rejected).status_code == 202


def _team(host):
    created = host.client.post(f"{API}/teams", headers=host.owner.headers, json={"name": "协作测试"})
    assert created.status_code in (200, 201), created.text
    team_id = created.json()["id"]
    invitation = host.client.post(
        f"{API}/teams/{team_id}/invitations", headers=host.owner.headers,
        json={"email": host.member.email, "role": "member"},
    )
    assert invitation.status_code in (200, 201), invitation.text
    accepted = host.client.post(
        f"{API}/teams/invitations/{invitation.json()['id']}/accept", headers=host.member.headers,
    )
    assert accepted.status_code == 204, accepted.text
    return team_id


def _team_file(host, team_id, owner, number):
    upload = _upload(host.client, owner, number)
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["id"]
    attached = host.client.post(
        f"{API}/teams/{team_id}/files", headers=owner.headers, json={"file_id": file_id},
    )
    assert attached.status_code in (200, 201), attached.text
    return file_id


def test_mysql_immediate_claim_in_second_half_of_second(host, monkeypatch):
    from ocr_service import db, queue_limits

    stamp = db.now().replace(microsecond=800000)
    monkeypatch.setattr(db, "now", lambda: stamp)
    monkeypatch.setattr(queue_limits, "now", lambda: stamp)
    file_id = _upload(host.client, host.owner).json()["id"]
    response = _enqueue(host.client, host.owner, file_id)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    with host.sessions() as session:
        assert session.get(Job, job_id).available_at == stamp.replace(microsecond=0)
    lease = claim(host.sessions, host.app.state.ocr_settings)
    assert lease and lease[0] == job_id


def test_mysql_team_race_refund_worker_and_idempotent_close(host):
    team = _team(host)
    members = [host.owner, host.member]
    response = host.client.put(
        f"{API}/team-quota/{team}", headers=host.admin.headers,
        json={"monthly_pages": 1, "storage_bytes": 1048576, "reason": "team concurrency test"},
    )
    assert response.status_code == 200, response.text
    entries = [(user, _team_file(host, team, user, i)) for i in range(2) for user in members]
    jobs = _check_race(host, entries, slots=1)
    winner, job = next(iter(jobs.items()))
    charged = next(user for user, file_id in entries if file_id == winner)
    other = next(user for user in members if user.id != charged.id)
    assert _personal(host, charged) == (1, 0)
    assert _personal(host, other) == (0, 0)
    cancelled = host.client.post(f"{API}/ocr/jobs/{job}/cancel", headers=charged.headers)
    assert cancelled.status_code == 200, cancelled.text
    assert _personal(host, charged) == (0, 0)

    # The first collaborator submits on the other member's file: bill the file owner.
    file_id = next(fid for user, fid in entries if user.id == other.id)
    retried = _enqueue(host.client, charged, file_id)
    assert retried.status_code == 202, retried.text
    assert _personal(host, charged) == (0, 0)
    assert _personal(host, other) == (1, 0)
    settings = host.app.state.ocr_settings
    lease = claim(host.sessions, settings)
    assert lease and lease[0] == retried.json()["id"]
    assert save_page(host.sessions, *lease, 1, result={"text": "团队结算"})
    complete_attempt(host.sessions, settings, *lease)
    recon = host.client.post(f"{API}/ocr-host/jobs/{lease[0]}/settle", headers=other.headers)
    assert recon.status_code == 200 and recon.json()["settled"] is False
    assert _personal(host, other) == (0, 1)
    assert _enqueue(host.client, charged, winner).status_code == 429
    with host.sessions() as session:
        reservations = dict(session.execute(text(
            "SELECT job_id, succeeded FROM pool_reservations WHERE team_id = :team"
        ), {"team": team}).all())
        assert reservations == {job: 0, lease[0]: 1}


def test_mysql_member_limits_block_then_release(host):
    team = _team(host)
    user = host.member
    path = f"{API}/team-quota/{team}/members/{user.id}"

    def assign(pages, storage):
        changed = host.client.put(
            path, headers=host.owner.headers,
            json={"monthly_pages": pages, "storage_bytes": storage, "reason": "allocation test"},
        )
        assert changed.status_code == 200, changed.text

    file_id = _upload(host.client, user).json()["id"]

    def attach():
        return host.client.post(f"{API}/teams/{team}/files", headers=user.headers,
                                json={"file_id": file_id})

    assign(0, 0)
    assert attach().status_code == 429
    assert host.client.get(f"{API}/teams/{team}/files", headers=user.headers).json() == []
    assign(0, 1048576)
    assert attach().status_code in (200, 201)
    assert _enqueue(host.client, user, file_id).status_code == 429
    assert _personal(host, user) == (0, 0)
    assign(None, None)
    assert _enqueue(host.client, user, file_id).status_code == 202
    assert _personal(host, user) == (1, 0)


def test_mysql_role_edits_affect_existing_session(host):
    member = host.member
    roles = f"{API}/rbac/roles"
    role = {"name": "文档录入", "permissions": ["view", "upload"]}
    created = host.client.post(roles, headers=host.admin.headers, json=role)
    assert created.status_code in (200, 201), created.text
    role_id = created.json()["id"]
    assign = f"{API}/rbac/users/{member.id}/roles"
    assert host.client.put(assign, headers=member.headers, json={"role_ids": [role_id]}).status_code == 403
    changed = host.client.put(assign, headers=host.admin.headers, json={"role_ids": [role_id]})
    assert changed.status_code in (200, 204), changed.text
    assert _upload(host.client, member).status_code == 201

    def permissions():
        return set(host.client.get(f"{API}/rbac/me", headers=member.headers).json()["permissions"])

    assert permissions() == {"view", "upload"}
    response = host.client.put(f"{roles}/{role_id}", headers=host.admin.headers,
                               json={**role, "permissions": ["view"]})
    assert response.status_code in (200, 204), response.text
    assert permissions() == {"view"}
    assert _upload(host.client, member, 2).status_code == 403
    restored = host.client.put(assign, headers=host.admin.headers, json={"role_ids": []})
    assert restored.status_code in (200, 204), restored.text
    assert "upload" in permissions()
    assert _upload(host.client, member, 3).status_code == 201
