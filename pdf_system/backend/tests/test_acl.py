"""仅用 conftest 的隔离数据库及临时文件验证协作授权。"""
from datetime import timedelta, timezone
from io import BytesIO

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select

from backend.models import AuditLog, User, now
from backend.modules.acl.models import FileGrant
from backend.modules.rbac.models import Role, UserRole
from .conftest import auth, pdf_bytes, png_bytes, register

API = "/api/v1"
RECEIVED = f"{API}/acl/received"
EMAIL = "guest@example.com"


def _upload(client, owner, data=None):
    payload = ("demo.png", data, "image/png") if data else ("demo.pdf", pdf_bytes(2), "application/pdf")
    response = client.post(f"{API}/files", headers=owner, files={"file": payload})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def pair(client):
    owner = auth(register(client))
    guest = auth(register(client, EMAIL))
    fid = _upload(client, owner)
    return owner, guest, fid, f"{API}/acl/files/{fid}"


def _save(client, path, owner, *permissions, **kwargs):
    response = client.put(path, headers=owner, json=dict(email=EMAIL, permissions=permissions, **kwargs))
    assert response.status_code == 200, response.text
    return response.json()


def test_grant_overwrite_revoke_and_private_lists(env, pair):
    _, app, client = env
    owner, guest, fid, path = pair
    source = f"{API}/files/{fid}/content"
    assert client.get(RECEIVED).status_code == 401
    assert client.get(path + "/permissions", headers=guest).status_code == 404
    response = client.put(path, headers=owner, json={"email": "  GUEST@EXAMPLE.COM ", "permissions": ["view"]})
    assert response.status_code == 200, response.text
    grant = response.json()
    assert grant["email"] == EMAIL and grant["expired"] is False
    assert client.get(path, headers=owner).json() == [grant]
    assert client.get(path + "/permissions", headers=guest).json() == {
        "permissions": ["view"], "can_manage": False, "can_settle": False,
    }
    files = client.get(RECEIVED, headers=guest).json()
    assert len(files) == 1 and files[0]["file_id"] == fid and files[0]["permissions"] == ["view"]
    assert client.get(f"{API}/files", headers=guest).json() == []
    assert client.get(source, headers=guest).status_code == 403
    page = client.get(path + "/pages/2", headers=guest)
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG")
    assert "no-store" in page.headers["cache-control"]
    assert client.get(path + "/pages/3", headers=guest).status_code == 422

    amended = _save(client, path, owner, "download", "view", "share")
    assert amended["id"] == grant["id"] and len(client.get(path, headers=owner).json()) == 1
    assert client.get(source, headers=guest).content.startswith(b"%PDF-")
    assert client.get(path, headers=guest).status_code == 404
    assert client.put(path, headers=guest, json={"email": EMAIL, "permissions": ["view"]}).status_code == 404
    gid = grant["id"]
    assert client.delete(f"{path}/{gid}", headers=guest).status_code == 404
    second = _upload(client, owner)
    assert client.delete(f"{API}/acl/files/{second}/{gid}", headers=owner).status_code == 404
    assert client.delete(f"{path}/{gid}", headers=owner).status_code == 204
    assert client.get(RECEIVED, headers=guest).json() == []
    for url in [source, path + "/pages/1", path + "/permissions"]:
        assert client.get(url, headers=guest).status_code == 404
    with app.state.sessions() as session:
        events = set(session.scalars(select(AuditLog.action).where(AuditLog.resource_id == fid)))
        assert {"acl_granted", "acl_revoked"} <= events


def test_expiration_and_input_validation(env, pair):
    _, app, client = env
    owner, guest, _, path = pair
    valid = {"email": EMAIL, "permissions": ["view"]}
    for changes in [{"email": "alice@example.com"}, {"permissions": ["edit"]},
                    {"permissions": ["view", "admin"]}, {"user_id": "other"},
                    {"expires_at": (now() - timedelta(seconds=5)).isoformat()}]:
        assert client.put(path, headers=owner, json={**valid, **changes}).status_code == 422
    assert client.put(path, headers=owner, json={**valid, "email": "none@example.com"}).status_code == 404
    expiry = (now() + timedelta(days=1)).replace(tzinfo=timezone.utc)
    grant = _save(client, path, owner, "view", expires_at=expiry.astimezone(timezone(timedelta(hours=8))).isoformat())
    assert grant["expires_at"] == expiry.replace(tzinfo=None).isoformat() + "Z"
    with app.state.sessions.begin() as session:
        session.get(FileGrant, grant["id"]).expires_at = now() - timedelta(seconds=1)
    assert client.get(path, headers=owner).json()[0]["expired"] is True
    assert client.get(RECEIVED, headers=guest).json() == []
    assert client.get(path + "/pages/1", headers=guest).status_code == 404


def test_role_ceiling_applies_to_owner_and_recipient_without_relogin(env, pair):
    _, app, client = env
    owner, guest, fid, path = pair
    _save(client, path, owner, "view", "edit", "ocr", "download", "share")
    with app.state.sessions.begin() as session:
        role = Role(name="仅查看", name_key="仅查看", permissions=["view"])
        session.add(role)
        session.flush()
        for user_id in session.scalars(select(User.id)).all():
            session.add(UserRole(user_id=user_id, role_id=role.id))
    for headers in [owner, guest]:
        assert client.get(path + "/permissions", headers=headers).json() == {
            "permissions": ["view"], "can_manage": False, "can_settle": headers == owner,
        }
        assert client.get(f"{API}/files/{fid}/content", headers=headers).status_code == 403
        assert client.patch(f"{API}/files/{fid}", headers=headers, json={"name": "new.pdf"}).status_code == 403
        assert client.post(f"{API}/files", headers=headers,
                           files={"file": ("x.png", png_bytes(), "image/png")}).status_code == 403
    assert client.get(path, headers=owner).status_code == 403
    with app.state.sessions.begin() as session:
        session.scalar(select(User).where(User.email == EMAIL)).role = "admin"
    assert client.get(path + "/permissions", headers=guest).json()["can_manage"] is True
    assert client.get(path, headers=guest).status_code == 200
    with app.state.sessions.begin() as session:
        session.scalar(select(User).where(User.email == EMAIL)).disabled = True
    assert client.get(path + "/pages/1", headers=guest).status_code == 401


def test_image_preview_strips_embedded_metadata(client):
    owner = auth(register(client))
    guest = auth(register(client, EMAIL))
    data = BytesIO()
    info = PngInfo()
    info.add_text("Comment", "private-source-metadata")
    Image.new("RGB", (60, 40), "white").save(data, format="PNG", pnginfo=info)
    fid = _upload(client, owner, data.getvalue())
    path = f"{API}/acl/files/{fid}"
    _save(client, path, owner, "view")
    page = client.get(path + "/pages/1", headers=guest)
    assert page.status_code == 200 and page.content != data.getvalue()
    assert b"private-source-metadata" not in page.content
    with Image.open(BytesIO(page.content)) as image:
        assert image.size == (60, 40)


def test_team_grant_requires_current_membership_and_combines_actions(env, pair):
    from backend.modules.teams.models import Team, TeamFile, TeamMember

    _, app, client = env
    owner, guest, fid, path = pair
    with app.state.sessions.begin() as session:
        owner_id = session.scalar(select(User.id).where(User.email == "alice@example.com"))
        guest_id = session.scalar(select(User.id).where(User.email == EMAIL))
        team = Team(owner_id=owner_id, name="协作测试")
        session.add(team)
        session.flush()
        team_id = team.id
        session.add(TeamMember(team_id=team_id, user_id=owner_id, role="owner"))
        session.add(TeamFile(team_id=team_id, file_id=fid))
    body = {"email": EMAIL, "permissions": ["view", "share"]}
    assert client.put(path, headers=owner, json=body).status_code == 403
    with app.state.sessions.begin() as session:
        session.add(TeamMember(team_id=team_id, user_id=guest_id, role="member"))
    _save(client, path, owner, "view", "share")
    rights = client.get(path + "/permissions", headers=guest).json()
    assert set(rights["permissions"]) == {"view", "download", "edit", "ocr", "share"}
    assert not rights["can_manage"] and not rights["can_settle"]
    with app.state.sessions.begin() as session:
        # 即使旧库残留直接授权，也必须根据实时成员关系拒绝访问。
        session.delete(session.get(TeamMember, (team_id, guest_id)))
    assert client.get(RECEIVED, headers=guest).json() == []
    assert client.get(path + "/permissions", headers=guest).status_code == 404
    assert client.get(path + "/pages/1", headers=guest).status_code == 404


def test_viewer_owner_can_settle_but_cannot_manage(env, pair):
    _, app, client = env
    owner, guest, _, path = pair
    _save(client, path, owner, "view", "ocr")
    with app.state.sessions.begin() as session:
        session.scalar(select(User).where(User.email == "alice@example.com")).role = "viewer"
    rights = client.get(path + "/permissions", headers=owner).json()
    assert rights["can_settle"] and not rights["can_manage"]
    assert client.get(path + "/permissions", headers=guest).json()["can_settle"] is False
