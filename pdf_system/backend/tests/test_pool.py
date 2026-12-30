"""团队配额。每例独立 SQLite 与临时文件，直接驱动队列，不启动推理或后台服务。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.models import AuditLog, File, QuotaAccount, QuotaLedger, User, uid
from backend.modules.pool import service
from backend.modules.pool.models import PoolReservation
from backend.modules.teams.models import Team, TeamFile, TeamMember
from .conftest import auth, make_env, pdf_bytes, register


POOL = "/api/v1/team-quota"
JOBS = "/api/v1/ocr/jobs"


def account(client, name):
    headers = auth(register(client, f"{name}@example.com"))
    response = client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"], headers


@pytest.fixture
def pool(tmp_path):
    _, app, client = make_env(tmp_path, redis_url="")
    admin_id, admin = account(client, "system")
    owner_id, owner = account(client, "owner")
    member_id, member = account(client, "member")
    team_id = uid()
    with app.state.sessions.begin() as session:
        session.get(User, admin_id).role = "admin"
        session.add(Team(id=team_id, name="配额测试", owner_id=owner_id))
        session.flush()
        session.add_all([
            TeamMember(team_id=team_id, user_id=owner_id, role="owner"),
            TeamMember(team_id=team_id, user_id=member_id, role="member"),
        ])
    return Pool(app, client, team_id, admin, owner, member, owner_id, member_id)


@dataclass
class Pool:
    app: FastAPI
    client: TestClient
    team_id: str
    admin: dict
    owner: dict
    member: dict
    owner_id: str
    member_id: str

    def status(self, headers):
        response = self.client.get(POOL, headers=headers)
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert len(items) == 1 and items[0]["team_id"] == self.team_id
        return items[0]

    def change(self, headers, pages, storage, user_id=None, expected=200):
        url = f"{POOL}/{self.team_id}"
        if user_id is not None:
            url += f"/members/{user_id}"
        body = {"monthly_pages": pages, "storage_bytes": storage, "reason": "调整测试余额"}
        result = self.client.put(url, headers=headers, json=body)
        assert result.status_code == expected, result.text
        return result.json()

    def upload(self, headers, data):
        result = self.client.post("/api/v1/files", headers=headers,
                                  files={"file": ("sample.pdf", data, "application/pdf")})
        assert result.status_code == 201, result.text
        return result.json()["id"]

    def attach(self, file_id):
        with self.app.state.sessions.begin() as session:
            service.attach(session, self.team_id, session.get(File, file_id))
            # 关联由 teams 负责，容量校验不能自行写入。
            session.flush()
            assert session.scalar(select(TeamFile).where(TeamFile.file_id == file_id)) is None
            session.add(TeamFile(team_id=self.team_id, file_id=file_id))

    def enqueue(self, file_id, expected=202):
        # 由系统管理员代发，始终向文件所有者计费。
        response = self.client.post(JOBS, headers=self.admin, json={"file_id": file_id})
        assert response.status_code == expected, response.text
        return response.json().get("id")

    def assert_usage(self, reserved, used):
        status = self.status(self.member)
        personal = self.client.get("/api/v1/quota", headers=self.member).json()
        for row in (status["team"], status["members"][0], personal):
            assert (row["pages_reserved"], row["pages_used"]) == (reserved, used)
        actor = self.client.get("/api/v1/quota", headers=self.admin).json()
        assert (actor["pages_reserved"], actor["pages_used"]) == (0, 0)


def test_access_validation_and_audit(pool):
    c = pool.client
    assert c.get(POOL).status_code == 401
    _, stranger = account(c, "stranger")
    assert c.get(POOL, headers=stranger).json()["items"] == []
    pool.change(stranger, 1, 1, pool.member_id, expected=404)
    pool.change(pool.member, 1, 1, pool.member_id, expected=403)
    pool.change(pool.owner, 1, 1, expected=403)
    me = pool.status(pool.member)
    assert not me["can_manage"] and not me["can_set_team"]
    assert [m["user_id"] for m in me["members"]] == [pool.member_id]
    assert len(pool.status(pool.owner)["members"]) == 2
    assert pool.status(pool.admin)["can_set_team"]
    for pages, size in [(True, 1), (-1, 1), (1, -1), (1, 2**53)]:
        pool.change(pool.admin, pages, size, expected=422)
    pool.change(pool.admin, 10, 100)
    pool.change(pool.owner, 4, 50, pool.member_id)
    with pool.app.state.sessions() as session:
        changes = session.scalars(select(AuditLog).where(AuditLog.action.in_(
            ["team_quota_changed", "member_quota_changed"]))).all()
        assert sorted(row.action for row in changes) == ["member_quota_changed", "team_quota_changed"]
        assert all(row.detail["reason"] == "调整测试余额" for row in changes)
        assert next(row.actor_id for row in changes if row.action == "member_quota_changed") == pool.owner_id


def test_allocation_reclaim_and_team_admin(pool):
    manager_id, manager = account(pool.client, "manager")
    with pool.app.state.sessions.begin() as session:
        session.add(TeamMember(team_id=pool.team_id, user_id=manager_id, role="admin"))
    pool.change(pool.admin, 10, 100)
    pool.change(manager, 7, 40, pool.member_id)
    pool.change(manager, 4, 60, pool.owner_id, expected=409)
    pool.change(manager, 3, 61, pool.owner_id, expected=409)
    pool.change(pool.admin, 6, 100, expected=409)
    assert pool.status(manager)["unallocated"] == {"monthly_pages": 3, "storage_bytes": 60}
    pool.change(manager, 0, 0, pool.member_id)
    result = pool.change(manager, 10, 100, pool.owner_id)
    assert result["unallocated"] == {"monthly_pages": 0, "storage_bytes": 0}
    result = pool.change(manager, None, None, pool.owner_id)
    assert result["unallocated"] == {"monthly_pages": 10, "storage_bytes": 100}


def test_storage_member_cap_and_shared_balance(pool):
    data = pdf_bytes(1)
    size = len(data)
    first, second = (pool.upload(pool.member, data) for _ in range(2))
    other = pool.upload(pool.owner, data)
    pool.change(pool.admin, 10, 2 * size)
    pool.change(pool.owner, 2, size, pool.member_id)
    pool.attach(first)
    with pytest.raises(HTTPException) as member_limit:
        pool.attach(second)
    assert member_limit.value.status_code == 429
    pool.change(pool.owner, 2, size - 1, pool.member_id, expected=409)
    pool.attach(other)
    view = pool.status(pool.member)
    assert view["team"]["storage_used"] == 2 * size
    assert view["members"][0]["storage_used"] == size
    pool.change(pool.owner, None, None, pool.member_id)
    with pytest.raises(HTTPException) as team_limit:
        pool.attach(second)
    assert team_limit.value.status_code == 429
    pool.change(pool.admin, 10, 3 * size)
    pool.attach(second)
    assert pool.status(pool.member)["members"][0]["storage_used"] == 2 * size


def test_concurrent_allocations_do_not_oversubscribe(pool):
    pool.change(pool.admin, 10, 100)

    def allocate(user_id):
        return pool.client.put(f"{POOL}/{pool.team_id}/members/{user_id}", headers=pool.owner,
                               json={"monthly_pages": 7, "storage_bytes": 60}).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(allocate, [pool.owner_id, pool.member_id])) == [200, 409]
    assert pool.status(pool.owner)["unallocated"] == {"monthly_pages": 3, "storage_bytes": 40}


def test_departure_reclaims_only_unused_allocation(pool):
    from backend.core.principal import Principal
    from backend.models import current_month
    from backend.modules.teams.service import change_member

    pool.change(pool.admin, 10, 100)
    pool.change(pool.owner, 7, 60, pool.member_id)
    with pool.app.state.sessions.begin() as session:
        session.add(PoolReservation(job_id=uid(), team_id=pool.team_id, user_id=pool.member_id,
                                    month=current_month(), pages=4, succeeded=2))
        change_member(session, Principal(pool.owner_id), pool.team_id, pool.member_id)
    assert pool.client.get(POOL, headers=pool.member).json()["items"] == []
    assert pool.status(pool.owner)["unallocated"] == {"monthly_pages": 8, "storage_bytes": 100}
    with pool.app.state.sessions.begin() as session:
        session.add(TeamMember(team_id=pool.team_id, user_id=pool.member_id, role="member"))
    row = pool.status(pool.member)["members"][0]
    assert row["monthly_pages"] is None and row["storage_bytes"] is None
    assert row["pages_used"] == 2 and row["pages_remaining"] == 8


def test_personal_member_and_team_rejections_are_atomic(pool):
    document = pool.upload(pool.member, pdf_bytes(2))
    pool.attach(document)
    pool.change(pool.admin, 2, 10**6)
    pool.change(pool.owner, 1, None, pool.member_id)
    pool.enqueue(document, expected=429)
    pool.assert_usage(0, 0)
    pool.change(pool.owner, None, None, pool.member_id)
    # 团队还剩两页，但其中一页已划给其他成员。
    pool.change(pool.owner, 1, None, pool.owner_id)
    pool.enqueue(document, expected=429)
    pool.change(pool.owner, None, None, pool.owner_id)
    url = f"/api/v1/quota/users/{pool.member_id}"
    for limit, expected in [(1, 429), (2, 202)]:
        policy = {"monthly_pages": limit, "storage_bytes": None}
        assert pool.client.put(url, headers=pool.admin, json=policy).status_code == 200
        pool.assert_usage(0, 0)
        with pool.app.state.sessions() as session:
            assert session.scalar(select(PoolReservation)) is None
            assert session.scalar(select(QuotaLedger)) is None
        job = pool.enqueue(document, expected=expected)
    pool.assert_usage(2, 0)
    pool.change(pool.admin, 1, 10**6, expected=409)
    pool.change(pool.owner, 1, None, pool.member_id, expected=409)
    assert pool.client.post(f"{JOBS}/{job}/cancel", headers=pool.admin).status_code == 200
    pool.assert_usage(0, 0)
    pool.enqueue(document)
    pool.assert_usage(2, 0)


def test_private_file_uses_only_personal_quota(pool):
    pool.change(pool.admin, 0, 0)
    document = pool.upload(pool.member, pdf_bytes(1))
    with pytest.raises(HTTPException) as denied:
        pool.attach(document)
    assert denied.value.status_code == 429
    job = pool.enqueue(document)
    view = pool.status(pool.member)
    for row in (view["team"], view["members"][0]):
        assert (row["storage_used"], row["pages_reserved"], row["pages_used"]) == (0, 0, 0)
    assert pool.client.get("/api/v1/quota", headers=pool.member).json()["pages_reserved"] == 1
    with pool.app.state.sessions() as session:
        assert session.get(PoolReservation, job) is None
    assert pool.client.post(f"{JOBS}/{job}/cancel", headers=pool.admin).status_code == 200
    pool.assert_usage(0, 0)


@pytest.mark.parametrize("successes", [0, 1, 2])
def test_worker_refund_and_repeated_settlement(pool, successes):
    from ocr_service.queue import claim, complete_attempt, save_page

    document = pool.upload(pool.member, pdf_bytes(2))
    pool.attach(document)
    job = pool.enqueue(document)
    settle = f"/api/v1/ocr-host/jobs/{job}/settle"
    assert pool.client.post(settle, headers=pool.member).status_code == 409
    pool.assert_usage(2, 0)
    sessions = pool.app.state.ocr_sessions
    cfg = pool.app.state.ocr_settings
    lease = claim(sessions, cfg)
    assert lease and lease[0] == job
    for page in (1, 2):
        if page <= successes:
            assert save_page(sessions, *lease, page, result={"text": "ok"})
        else:
            assert save_page(sessions, *lease, page, error="test_failure")
    complete_attempt(sessions, replace(cfg, max_attempts=1), *lease)
    pool.assert_usage(0, successes)
    for _ in range(2):
        assert pool.client.post(settle, headers=pool.member).json()["settled"] is False
    pool.assert_usage(0, successes)
    with sessions() as session:
        rows = session.scalars(select(PoolReservation).where(PoolReservation.job_id == job)).all()
        assert len(rows) == 1
        assert (rows[0].user_id, rows[0].pages, rows[0].succeeded) == (pool.member_id, 2, successes)
    # 彻底删除可退还存储空间，已成功识别的页数不能随文件一同消失。
    assert pool.client.delete(f"/api/v1/files/{document}/purge", headers=pool.member).status_code == 204
    assert pool.status(pool.member)["team"]["storage_used"] == 0
    pool.assert_usage(0, successes)


def test_cancel_across_months_charges_saved_page_to_reservation_month(pool, monkeypatch):
    from backend.modules.quota import service as personal
    from ocr_service.queue import claim, save_page

    document = pool.upload(pool.member, pdf_bytes(2))
    pool.attach(document)
    with monkeypatch.context() as patch:
        patch.setattr(personal, "current_month", lambda: "2024-12")
        job = pool.enqueue(document)
    sessions = pool.app.state.ocr_sessions
    lease = claim(sessions, pool.app.state.ocr_settings)
    assert lease and lease[0] == job
    assert save_page(sessions, *lease, 1, result={"text": "saved"})
    assert pool.client.post(f"{JOBS}/{job}/cancel", headers=pool.admin).status_code == 200
    pool.assert_usage(0, 0)
    with sessions() as session:
        row = session.scalar(select(PoolReservation).where(PoolReservation.job_id == job))
        assert (row.month, row.pages, row.succeeded) == ("2024-12", 2, 1)
        old = session.get(QuotaAccount, (pool.member_id, "2024-12"))
        assert (old.pages_reserved, old.pages_used) == (0, 1)
