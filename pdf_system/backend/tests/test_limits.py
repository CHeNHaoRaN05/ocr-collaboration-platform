"""Limits use only the fixture's disposable database and storage."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select

from backend.models import AuditLog, User
from backend.modules.limits import counter
from backend.modules.teams.models import Team, TeamFile, TeamMember
from .conftest import auth, make_env, png_bytes, register

LIMITS = "/api/v1/limits"
JOBS = "/api/v1/ocr/jobs"
QUOTA = "/api/v1/quota"


def account(app, client, name, role="user"):
    email = f"{name}@example.com"
    token = register(client, email)
    with app.state.sessions.begin() as session:
        user = session.scalars(select(User).where(User.email == email)).one()
        user.role = role
        return user.id, auth(token)


def team_for(app, *members):
    with app.state.sessions.begin() as session:
        team = Team(name="限流验证", owner_id=members[0])
        session.add(team)
        session.flush()
        for index, ident in enumerate(members):
            session.add(TeamMember(team_id=team.id, user_id=ident, role="owner" if not index else "member"))
        return team.id


def set_policy(client, admin, **values):
    response = client.put(LIMITS, headers=admin, json=values)
    assert response.status_code == 200, response.text
    return response.json()


def test_admin_validation_role_and_reset(tmp_path, monkeypatch):
    clock = [12]
    monkeypatch.setattr(counter, "time", SimpleNamespace(time=lambda: clock[0]))
    _, app, client = make_env(tmp_path, ocr_enabled=False, redis_url="")
    _, admin = account(app, client, "admin", "admin")
    _, viewer = account(app, client, "reader", "viewer")
    _, user = account(app, client, "worker")
    assert client.get(LIMITS).status_code == 401
    assert client.put(LIMITS, headers=user, json={"user_rpm": 10}).status_code == 403
    for bad in ({"user_rpm": False}, {"admin_rpm": 0}, {"unknown": 1},
                {"teams": {"missing": {"rpm": 2, "running": 1}}}):
        assert client.put(LIMITS, headers=admin, json=bad).status_code == 422
    data = set_policy(client, admin, viewer_rpm=1, user_rpm=2, anonymous_rpm=1)
    assert data["backend"] == "local" and data["running"] == 0
    clock[0] = 72
    assert client.get(QUOTA, headers=viewer).status_code == 200
    blocked = client.get(QUOTA, headers=viewer)
    assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "48"
    assert [client.get(QUOTA, headers=user).status_code for _ in range(3)] == [200, 200, 429]
    assert [client.get(QUOTA).status_code for _ in range(2)] == [401, 429]
    assert client.get("/health").status_code == 200
    stats = client.get(LIMITS, headers=admin).json()
    assert (stats["requests"], stats["rejected"]) == (7, 3)
    clock[0] = 120
    assert client.get(QUOTA, headers=viewer).status_code == 200
    with app.state.sessions() as session:
        entry = session.scalars(select(AuditLog).where(AuditLog.action == "limits_updated")).one()
        assert entry.detail["after"]["user_rpm"] == 2


def test_shared_team_and_user_budgets(tmp_path, monkeypatch):
    monkeypatch.setattr(counter, "time", SimpleNamespace(time=lambda: 42))
    _, app, client = make_env(tmp_path, redis_url="", ocr_enabled=False)
    _, admin = account(app, client, "admin", "admin")
    a, first = account(app, client, "first")
    b, second = account(app, client, "second")
    tid = team_for(app, a, b)
    set_policy(client, admin, user_rpm=1, teams={tid: {"rpm": 2, "running": 1}})
    assert [client.get(QUOTA, headers=h).status_code for h in (first, first, second)] == [200, 429, 200]
    data = set_policy(client, admin, user_rpm=10)
    assert data["teams"][0]["requests"] == 2
    assert client.get(QUOTA, headers=second).status_code == 429
    set_policy(client, admin, teams={})
    assert client.get(QUOTA, headers=second).status_code == 200


def upload(client, headers, name):
    response = client.post("/api/v1/files", headers=headers,
                           files={"file": (name + ".png", png_bytes(), "image/png")})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def enqueue(client, headers, file_id):
    return client.post(JOBS, headers=headers, json={"file_id": file_id})


def test_capacity_atomic_rollback_and_cancel(tmp_path):
    _, app, client = make_env(tmp_path, redis_url="")
    assert app.state.ocr_mounted
    from ocr_service.queue import claim, heartbeat
    _, admin = account(app, client, "admin", "admin")
    _, user = account(app, client, "owner")
    files = [upload(client, user, f"doc-{n}") for n in range(2)]
    set_policy(client, admin, queue_capacity=1)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda ident: enqueue(client, user, ident), files))
    assert sorted(r.status_code for r in results) == [202, 429]
    rejected = next(i for i, r in enumerate(results) if r.status_code == 429)
    assert "队列" in results[rejected].json()["detail"]
    assert client.get(QUOTA, headers=user).json()["pages_reserved"] == 1
    sessions, cfg = app.state.ocr_sessions, app.state.ocr_settings
    job_id, token = claim(sessions, cfg)
    assert enqueue(client, user, files[rejected]).status_code == 429
    assert client.post(f"{JOBS}/{job_id}/cancel", headers=user).status_code == 200
    assert not heartbeat(sessions, cfg, job_id, token)
    assert client.get(QUOTA, headers=user).json()["pages_reserved"] == 0
    assert enqueue(client, user, files[rejected]).status_code == 202


def test_workers_skip_full_owner_and_team_and_reclaim_lease(tmp_path):
    _, app, client = make_env(tmp_path, redis_url="")
    assert app.state.ocr_mounted
    from ocr_service.db import Job, now
    from ocr_service.queue import claim, heartbeat
    _, admin = account(app, client, "admin", "admin")
    a, first = account(app, client, "first")
    b, second = account(app, client, "second")
    _, third = account(app, client, "third")
    tid = team_for(app, a, b)
    set_policy(client, admin, user_running=1, teams={tid: {"rpm": 500, "running": 1}})
    jobs = []
    for index, owner in enumerate((first, first, second, third)):
        file_id = upload(client, owner, f"doc-{index}")
        if index in (0, 2):
            with app.state.sessions.begin() as session:
                session.add(TeamFile(file_id=file_id, team_id=tid))
        result = enqueue(client, owner, file_id)
        assert result.status_code == 202, result.text
        jobs.append(result.json()["id"])
    sessions, cfg = app.state.ocr_sessions, app.state.ocr_settings
    with ThreadPoolExecutor(4) as workers:
        leases = [item for item in workers.map(lambda _: claim(sessions, cfg), range(4)) if item]
    assert sorted(item[0] for item in leases) == sorted([jobs[0], jobs[3]])
    stats = client.get(LIMITS, headers=admin).json()
    assert (stats["running"], stats["queued"], stats["teams"][0]["running"]) == (2, 2, 1)
    with sessions.begin() as session:
        session.get(Job, jobs[0]).lease_until = now() - timedelta(seconds=1)
    assert client.get(LIMITS, headers=admin).json()["expired"] == 1
    job_id, token = claim(sessions, cfg)
    assert job_id == jobs[0] and token != dict(leases)[job_id]
    assert not heartbeat(sessions, cfg, job_id, dict(leases)[job_id])
    assert client.post(f"{JOBS}/{job_id}/cancel", headers=first).status_code == 200
    assert claim(sessions, cfg)[0] == jobs[1]
    assert claim(sessions, cfg)[0] == jobs[2]
    assert claim(sessions, cfg) is None
