"""配额与使用统计接口测试（甲，FR-QTA-01/02/03/04）。

依赖 conftest.make_env：独立 SQLite + 真实 app。
"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from backend.models import AuditLog, User
from .conftest import auth, register, png_bytes, pdf_bytes


def test_quota_requires_token(client):
    assert client.get("/api/v1/quota").status_code == 401
    assert client.get("/api/v1/quota/overview").status_code == 401


def test_quota_shape(client):
    token = register(client)
    r = client.get("/api/v1/quota", headers=auth(token))
    assert r.status_code == 200, r.text
    assert set(r.json().keys()) >= {
        "month", "pages_reserved", "pages_used", "pages_committed"
    }


def test_overview_shape(client):
    token = register(client)
    r = client.get("/api/v1/quota/overview", headers=auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    # files / storage_bytes 为本账户文件量与会用量；quota 为 OCR 额度
    assert isinstance(body["files"], int)
    assert isinstance(body["storage_bytes"], int)
    assert isinstance(body["quota"], dict)


def test_quota_is_per_user(client):
    """始终返回调用者自己的配额，与管理员身份无关。"""
    a = register(client, "qa@example.com")
    b = register(client, "qb@example.com")
    ra = client.get("/api/v1/quota", headers=auth(a)).json()
    rb = client.get("/api/v1/quota", headers=auth(b)).json()
    # 两个独立账户的额度结构一致（各自隔离）
    assert set(ra.keys()) == set(rb.keys())


@pytest.fixture
def members(env):
    _, app, client = env
    admin = auth(register(client, "admin@example.com"))
    user = auth(register(client))
    with app.state.sessions.begin() as session:
        session.scalar(select(User).where(User.email == "admin@example.com")).role = "admin"
    uid = client.get("/api/v1/auth/me", headers=user).json()["id"]
    return admin, user, f"/api/v1/quota/users/{uid}"


def upload(client, headers):
    return client.post("/api/v1/files", files={"file": ("a.png", png_bytes(), "image/png")}, headers=headers)


def test_admin_policy_validation_isolation_and_audit(env, members):
    settings, app, c = env
    admin, user, url = members
    values = {"monthly_pages": 0, "storage_bytes": 2**34}
    assert c.get(url).status_code == 401
    assert c.get(url, headers=user).status_code == 403
    assert c.put(url, headers=user, json=values).status_code == 403
    assert c.put(url+"x", headers=admin, json=values).status_code == 404
    for invalid in ({"monthly_pages": True}, {"storage_bytes": -1}, {"storage_bytes": 2**53},
                    {"pages_used": 0}, {"monthly_pages": "3"}):
        assert c.put(url, headers=admin, json={**values, **invalid}).status_code == 422
    for _ in range(2):
        assert c.put(url, headers=admin, json=values).json()["overrides"] == values
    assert c.get("/api/v1/quota", headers=admin).json()["pages_limit"] == settings.monthly_page_quota
    assert c.get("/api/v1/ocr-host/capabilities", headers=user).json()["quota_per_month"] == 0
    assert c.get("/api/v1/quota/overview", headers=user).json()["storage_limit"] == 2**34
    reset = c.put(url, headers=admin, json={"monthly_pages": None, "storage_bytes": None}).json()
    assert reset["quota"]["pages_limit"] == settings.monthly_page_quota
    assert reset["storage_limit"] == settings.storage_quota_bytes
    with app.state.sessions() as session:
        changes = session.scalars(select(AuditLog).where(AuditLog.action == "quota_changed")
                                  .order_by(AuditLog.created_at)).all()
        assert len(changes) == 2
        assert changes[0].detail["after"] == changes[1].detail["before"] == values
        assert changes[0].resource_id == url.split("/")[-1]


def test_concurrent_storage_trash_and_purge(env, members):
    settings, _, c = env
    admin, user, url = members
    size = len(png_bytes())
    assert c.put(url, headers=admin, json={"monthly_pages": None, "storage_bytes": size}).status_code == 200
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: upload(c, user), range(4)))
    assert sorted(r.status_code for r in results) == [201, 429, 429, 429]
    assert len(list((settings.storage_dir / "uploads").glob("*.bin"))) == 1
    path = "/api/v1/files/" + next(r for r in results if r.status_code == 201).json()["id"]
    assert c.delete(path, headers=user).status_code == 200
    overview = c.get("/api/v1/quota/overview", headers=user).json()
    assert overview["files"] == 0 and overview["storage_bytes"] == overview["trash_bytes"] == size
    assert upload(c, user).headers["X-Error-Code"] == "E_QUOTA_EXCEEDED"
    assert c.post(path+"/restore", headers=user).status_code == 200
    assert c.delete(path+"/purge", headers=user).status_code == 204
    assert upload(c, user).status_code == 201


def test_owner_limit_and_viewer_cannot_write(env, members):
    _, app, c = env
    assert app.state.ocr_mounted
    admin, user, url = members
    doc = upload(c, user).json()["id"]
    jobs = "/api/v1/ocr/jobs"
    def set_pages(n):
        return c.put(url, headers=admin, json={"monthly_pages": n, "storage_bytes": None}).json()["quota"]
    set_pages(0)
    for caller in (admin, user):
        result = c.post(jobs, headers=caller, json={"file_id": doc})
        assert result.status_code == 429 and "UTC" in result.json()["detail"]
    assert c.get(jobs, headers=user).json() == []
    assert set_pages(1)["pages_remaining"] == 1
    job = c.post(jobs, headers=admin, json={"file_id": doc}).json()["id"]
    assert set_pages(0)["pages_reserved"] == 1
    assert c.get("/api/v1/quota", headers=admin).json()["pages_reserved"] == 0
    uid = url.split("/")[-1]
    assert c.patch(f"/api/v1/auth/users/{uid}/role", headers=admin, json={"role": "viewer"}).status_code == 200
    assert c.get("/api/v1/quota/overview", headers=user).status_code == 200
    assert c.get(url, headers=user).status_code == 403
    assert upload(c, user).status_code == 403
    assert c.post(jobs, headers=user, json={"file_id": doc}).status_code == 403
    assert c.post(f"{jobs}/{job}/cancel", headers=user).status_code == 403
    # Reconciliation only reads the server's terminal counts. A queued job cannot be closed.
    assert c.post(f"/api/v1/ocr-host/jobs/{job}/settle", headers=user).status_code == 409
    assert c.post(f"{jobs}/{job}/cancel", headers=admin).status_code == 200
    assert set_pages(1)["pages_remaining"] == 1


def test_split_over_limit_rolls_back_all_derived_files(env, members):
    settings, _, c = env
    admin, user, url = members
    original = pdf_bytes(2)
    doc = c.post("/api/v1/files", headers=user, files={"file": ("doc.pdf", original, "application/pdf")}).json()
    path = f"/api/v1/files/{doc['id']}/split"
    parts = c.post(path, headers=user, json={"name": "probe", "every": 1}).json()
    for part in parts:
        assert c.delete(f"/api/v1/files/{part['id']}/purge", headers=user).status_code == 204
    limit = len(original) + parts[0]["size"] + 100
    assert c.put(url, headers=admin, json={"monthly_pages": None, "storage_bytes": limit}).status_code == 200
    assert c.post(path, headers=user, json={"name": "split", "every": 1}).status_code == 429
    assert c.get(url, headers=admin).json()["storage_bytes"] == len(original)
    assert len(list((settings.storage_dir / "uploads").glob("*.bin"))) == 1


@pytest.mark.parametrize("action", ["cancel", "trash", "purge"])
def test_cancel_preserves_charge_for_saved_pages(env, members, action):
    _, app, c = env
    _, user, _ = members
    from ocr_service.queue import claim, save_page
    doc = c.post("/api/v1/files", headers=user, files={"file": ("test.pdf", pdf_bytes(2), "application/pdf")}).json()
    path = f"/api/v1/files/{doc['id']}"
    job = c.post("/api/v1/ocr/jobs", headers=user, json={"file_id": doc["id"]}).json()["id"]
    sessions = app.state.ocr_sessions
    lease = claim(sessions, app.state.ocr_settings)
    assert save_page(sessions, *lease, 1, result={"text": "saved"})
    if action == "cancel":
        assert c.post(f"/api/v1/ocr/jobs/{job}/cancel", headers=user).status_code == 200
    elif action == "trash":
        assert c.delete(path, headers=user).status_code == 200
        assert c.post(path + "/restore", headers=user).status_code == 200
    else:
        assert c.delete(path + "/purge", headers=user).status_code == 204
    assert not save_page(sessions, *lease, 2, result={"text": "late"})
    if action != "purge":
        assert c.post(f"/api/v1/ocr-host/jobs/{job}/settle", headers=user).json()["settled"] is False
    q = c.get("/api/v1/quota", headers=user).json()
    assert (q["pages_used"], q["pages_reserved"]) == (1, 0)


def test_offline_delete_preserves_open_reservation(env, members, monkeypatch):
    from backend.modules.ocr import bridge
    _, _, c = env
    _, user, _ = members
    doc = upload(c, user).json()["id"]
    assert c.post("/api/v1/ocr/jobs", headers=user, json={"file_id": doc}).status_code == 202
    with monkeypatch.context() as m:
        m.setattr(bridge, "_ready", False)
        for suffix in ("", "/purge"):
            assert c.delete(f"/api/v1/files/{doc}{suffix}", headers=user).status_code == 503
    assert c.get(f"/api/v1/files/{doc}", headers=user).status_code == 200
    assert c.delete(f"/api/v1/files/{doc}/purge", headers=user).status_code == 204
    assert c.get("/api/v1/quota", headers=user).json()["pages_reserved"] == 0
