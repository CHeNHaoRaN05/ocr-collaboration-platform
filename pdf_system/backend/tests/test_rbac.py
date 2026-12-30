"""动态角色、权限上限与变更审计。每个用例使用独立 SQLite 和真实登录令牌。"""
from collections import Counter

import pytest
from sqlalchemy import select

from backend.core.principal import Principal
from backend.models import AuditLog, User
from backend.modules.rbac.service import allowed
from .conftest import auth, make_env, register


ROOT = "/api/v1/rbac"
ROLES = ROOT + "/roles"
USERS = ROOT + "/users"
ACTIONS = {"view", "download", "edit", "ocr", "share", "upload", "team_create"}


def account(app, client, role, name):
    email = f"{name}@example.com"
    headers = auth(register(client, email))
    with app.state.sessions.begin() as session:
        user = session.scalar(select(User).where(User.email == email))
        user.role = role
        return user.id, headers


@pytest.fixture
def rbac(tmp_path, monkeypatch):
    monkeypatch.setenv("PDF_REDIS_URL", "")
    _, app, client = make_env(tmp_path, ocr_enabled=False, _env_file=None)
    admin_id, admin = account(app, client, "admin", "manager")
    uid, user = account(app, client, "user", "member")
    return app, client, admin_id, admin, uid, user


def create(client, admin, name, permissions):
    body = {"name": name, "permissions": permissions, "description": "测试角色"}
    response = client.post(ROLES, headers=admin, json=body)
    assert response.status_code == 201, response.text
    role = response.json()
    assert role["name"] == name and role["description"] == body["description"]
    assert sorted(role["permissions"]) == sorted(permissions)
    assert role["user_count"] == 0
    return role["id"]


def assign(client, admin, uid, role_ids):
    response = client.put(f"{USERS}/{uid}/roles", headers=admin, json={"role_ids": role_ids})
    assert response.status_code == 200, response.text
    member = response.json()
    assert member["id"] == uid and sorted(member["role_ids"]) == sorted(role_ids)
    return member


def check_permissions(client, headers, expected):
    response = client.get(ROOT + "/me", headers=headers)
    assert response.status_code == 200, response.text
    assert sorted(response.json()["permissions"]) == sorted(expected)


def test_live_union_and_reset_with_same_token(rbac):
    app, client, _, admin, uid, user = rbac
    check_permissions(client, user, ACTIONS)
    first = create(client, admin, "阅览", ["view", "download"])
    second = create(client, admin, "识别", ["view", "ocr"])
    member = assign(client, admin, uid, [first, second])
    expected = {"view", "download", "ocr"}
    assert set(member["permissions"]) == expected
    check_permissions(client, user, expected)
    with app.state.sessions() as session:
        for subject in (session.get(User, uid), Principal(user_id=uid, role="user")):
            assert allowed(session, subject, "admin") is False
            for action in ACTIONS:
                assert allowed(session, subject, action) is (action in expected)

    edit = {"name": "仅上传", "permissions": ["upload"]}
    response = client.put(f"{ROLES}/{first}", json=edit, headers=admin)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == edit["name"]
    check_permissions(client, user, {"view", "ocr", "upload"})
    empty = create(client, admin, "暂停使用", [])
    assign(client, admin, uid, [empty])
    check_permissions(client, user, set())
    assign(client, admin, uid, [])
    check_permissions(client, user, ACTIONS)


def test_viewer_ceiling_admin_immunity_and_multiple_members(rbac):
    app, client, admin_id, admin, uid, user = rbac
    vid, viewer = account(app, client, "viewer", "reader")
    check_permissions(client, viewer, {"view", "download"})
    rid = create(client, admin, "读写", ["view", "edit", "upload", "team_create"])
    assign(client, admin, uid, [rid])
    member = assign(client, admin, vid, [rid])
    assert member["permissions"] == ["view"]
    check_permissions(client, viewer, {"view"})
    check_permissions(client, user, {"view", "edit", "upload", "team_create"})
    response = client.put(f"{USERS}/{admin_id}/roles", headers=admin, json={"role_ids": [rid]})
    assert response.status_code == 422
    check_permissions(client, admin, ACTIONS)
    with app.state.sessions() as session:
        system_admin = session.get(User, admin_id)
        assert all(allowed(session, system_admin, action) for action in ACTIONS)
        assert allowed(session, system_admin, "unknown") is False
    roles = client.get(ROLES, headers=admin).json()["items"]
    assert {r["id"]: r["user_count"] for r in roles} == {rid: 2}
    assert client.delete(f"{ROLES}/{rid}", headers=admin).status_code == 409
    check_permissions(client, viewer, {"view"})
    result = client.get(USERS, params={"keyword": "reader", "page": 1, "page_size": 1},
                        headers=admin).json()
    assert result["total"] == result["page"] == result["page_size"] == 1
    assert result["items"] == [member]
    assert "password_hash" not in member


def test_management_requires_system_admin_even_with_all_actions(rbac):
    _, client, _, admin, uid, user = rbac
    assert client.get(ROOT + "/me").status_code == 401
    rid = create(client, admin, "全业务权限", sorted(ACTIONS))
    assign(client, admin, uid, [rid])
    check_permissions(client, user, ACTIONS)
    body = {"name": "新角色", "permissions": ["view"]}
    for method, url, payload in [
        ("GET", ROLES, None), ("GET", USERS, None),
        ("POST", ROLES, body), ("PUT", f"{ROLES}/{rid}", body),
        ("DELETE", f"{ROLES}/{rid}", None),
        ("PUT", f"{USERS}/{uid}/roles", {"role_ids": []}),
    ]:
        assert client.request(method, url, json=payload).status_code == 401
        assert client.request(method, url, headers=user, json=payload).status_code == 403


def test_validation_and_failed_replacement_preserve_existing_grants(rbac):
    _, client, _, admin, uid, user = rbac
    rid = create(client, admin, "只读", ["view"])
    other = create(client, admin, "编辑", ["edit"])
    assign(client, admin, uid, [rid])
    body = {"name": "只读", "permissions": ["view"]}
    assert client.post(ROLES, headers=admin, json=body).status_code == 409
    assert client.put(f"{ROLES}/{other}", headers=admin, json=body).status_code == 409
    for name in ("admin", "viewer", "user", " ＡＤＭＩＮ ", " ", "a" * 65):
        assert client.post(ROLES, headers=admin, json={**body, "name": name}).status_code == 422
    for permission in ("admin", "manage_roles", "unknown"):
        invalid = {"name": "无效权限", "permissions": ["view", permission]}
        assert client.post(ROLES, headers=admin, json=invalid).status_code == 422
        assert client.put(f"{ROLES}/{rid}", headers=admin, json=invalid).status_code == 422
    missing = "0" * 32
    assert client.delete(f"{ROLES}/{missing}", headers=admin).status_code == 404
    assert client.put(f"{ROLES}/{missing}", headers=admin,
                      json={**body, "name": "新名称"}).status_code == 404
    assert client.put(f"{USERS}/{missing}/roles", headers=admin, json={"role_ids": [rid]}).status_code == 404
    response = client.put(f"{USERS}/{uid}/roles", headers=admin, json={"role_ids": [other, missing]})
    assert response.status_code == 404
    check_permissions(client, user, {"view"})


def test_only_committed_role_changes_are_audited(rbac):
    app, client, admin_id, admin, uid, _ = rbac
    rid = create(client, admin, "阅览", ["view"])
    assign(client, admin, uid, [rid])
    url = f"{ROLES}/{rid}"
    assert client.delete(url, headers=admin).status_code == 409
    body = {"name": "可下载", "permissions": ["view", "download"]}
    assert client.put(url, headers=admin, json=body).status_code == 200
    assign(client, admin, uid, [])
    response = client.delete(url, headers=admin)
    assert response.status_code == 200 and response.json()["ok"] is True
    assert client.get(ROLES, headers=admin).json()["items"] == []
    with app.state.sessions() as session:
        rows = session.scalars(select(AuditLog).where(AuditLog.action.startswith("rbac_"))).all()
        assert Counter(row.action for row in rows) == {
            "rbac_role_created": 1, "rbac_role_updated": 1,
            "rbac_roles_assigned": 2, "rbac_role_deleted": 1,
        }
        for row in rows:
            assert row.actor_id == admin_id
            assert row.resource_id == (uid if row.action == "rbac_roles_assigned" else rid)
            assert row.detail["before"] != row.detail["after"]
