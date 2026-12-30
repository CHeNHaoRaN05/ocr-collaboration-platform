"""团队接口联测。沿用 conftest 的临时 SQLite、独立存储和真实登录凭据。"""
from typing import NamedTuple

import pytest
from sqlalchemy import select

from backend.core.principal import Principal
from backend.models import File, User
from backend.modules.teams.service import member_role, team_can, team_for_file
from .conftest import auth, png_bytes, register

TEAMS = "/api/v1/teams"
FILES = "/api/v1/files"
INBOX = f"{TEAMS}/invitations"
JOBS = "/api/v1/ocr/jobs"


class Account(NamedTuple):
    id: str
    email: str
    headers: dict


def account(client, name):
    email = f"{name}@example.com"
    headers = auth(register(client, email))
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return Account(me.json()["id"], email, headers)


def create(client, owner, name="归档组"):
    response = client.post(TEAMS, headers=owner.headers, json={"name": name})
    assert response.status_code == 201, response.text
    team = response.json()
    assert (team["owner_id"], team["role"], team["name"]) == (owner.id, "owner", name)
    return f"{TEAMS}/{team['id']}"


@pytest.fixture
def group(client):
    owner = account(client, "owner")
    other = account(client, "other")
    return create(client, owner), owner, other


def invite(client, url, actor, target, role="member"):
    response = client.post(f"{url}/invitations", headers=actor.headers,
                           json={"email": target.email.upper(), "role": role})
    assert response.status_code == 201, response.text
    invitation = response.json()
    assert invitation["email"] == target.email
    assert invitation["role"] == role
    return invitation["id"]


def join(client, url, actor, target, role="member"):
    invitation = invite(client, url, actor, target, role)
    response = client.post(f"{INBOX}/{invitation}/accept", headers=target.headers)
    assert response.status_code == 204, response.text


def upload(client, actor, path=FILES):
    return client.post(path, headers=actor.headers, files={"file": ("doc.png", png_bytes(), "image/png")})


def ids(client, path, actor):
    response = client.get(path, headers=actor.headers)
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()]


def test_invitation_is_private_single_use_and_revocable(client, group):
    url, owner, recipient = group
    outsider = account(client, "outsider")
    outbox = f"{url}/invitations"
    assert client.get(TEAMS).status_code == 401
    assert client.get(f"{url}/members", headers=outsider.headers).status_code == 404
    assert client.post(outbox, headers=owner.headers,
                       json={"email": recipient.email, "role": "owner"}).status_code == 422
    first = invite(client, url, owner, recipient)
    assert ids(client, INBOX, recipient) == ids(client, outbox, owner) == [first]
    assert ids(client, INBOX, outsider) == ids(client, TEAMS, recipient) == []
    assert client.post(outbox, headers=owner.headers,
                       json={"email": recipient.email, "role": "member"}).status_code == 409
    assert client.post(f"{INBOX}/{first}/accept", headers=outsider.headers).status_code == 404
    assert client.post(f"{INBOX}/{first}/decline", headers=recipient.headers).status_code == 204
    assert client.post(f"{INBOX}/{first}/accept", headers=recipient.headers).status_code in (404, 409)
    second = invite(client, url, owner, recipient)
    assert client.delete(f"{outbox}/{second}", headers=owner.headers).status_code == 204
    assert client.post(f"{INBOX}/{second}/accept", headers=recipient.headers).status_code in (404, 409)
    assert ids(client, INBOX, recipient) == ids(client, TEAMS, recipient) == []
    third = invite(client, url, owner, recipient)
    assert client.post(f"{INBOX}/{third}/accept", headers=recipient.headers).status_code == 204
    assert client.post(f"{INBOX}/{third}/accept", headers=recipient.headers).status_code in (404, 409)
    assert ids(client, TEAMS, recipient) == [url.rsplit("/", 1)[1]]
    assert ids(client, outbox, owner) == []


def test_only_owner_can_promote_to_admin_and_transfer(client, group):
    url, owner, admin = group
    regular = account(client, "regular")
    join(client, url, owner, admin, "admin")
    members = f"{url}/members"
    assert client.post(f"{url}/invitations", headers=admin.headers,
                       json={"email": regular.email, "role": "admin"}).status_code == 403
    join(client, url, admin, regular, "guest")
    assert client.patch(f"{members}/{regular.id}", headers=admin.headers,
                        json={"role": "admin"}).status_code == 403
    assert client.delete(f"{members}/{owner.id}", headers=admin.headers).status_code == 403
    assert client.patch(f"{members}/{regular.id}", headers=admin.headers,
                        json={"role": "member"}).status_code == 204
    transfer = f"{url}/transfer"
    assert client.post(transfer, headers=admin.headers, json={"user_id": admin.id}).status_code == 403
    assert client.post(transfer, headers=owner.headers, json={"user_id": regular.id}).status_code == 204
    roles = client.get(members, headers=regular.headers).json()
    assert {row["user_id"]: row["role"] for row in roles} == {
        owner.id: "admin", admin.id: "admin", regular.id: "owner",
    }
    assert client.get(TEAMS, headers=owner.headers).json()[0]["owner_id"] == regular.id
    assert client.post(transfer, headers=owner.headers, json={"user_id": owner.id}).status_code == 403


def test_system_viewer_can_accept_guest_invite_but_cannot_create_or_upload(env, group):
    _, app, client = env
    url, owner, viewer = group
    with app.state.sessions.begin() as session:
        session.get(User, viewer.id).role = "viewer"
    assert client.post(TEAMS, headers=viewer.headers, json={"name": "受限团队"}).status_code == 403
    join(client, url, owner, viewer, "guest")
    assert upload(client, viewer, f"{url}/upload").status_code == 403
    assert ids(client, f"{url}/files", viewer) == []


def test_team_role_is_checked_on_each_file_request(env, group):
    _, app, client = env
    url, owner, member = group
    outsider = account(client, "outsider")
    join(client, url, owner, member)
    response = upload(client, owner, f"{url}/upload")
    assert response.status_code == 201, response.text
    fid = response.json()["id"]
    path = f"{FILES}/{fid}"
    assert ids(client, f"{url}/files", member) == [fid]
    assert ids(client, FILES, member) == []
    assert client.get(f"{url}/files", headers=outsider.headers).status_code == 404
    assert client.get(path, headers=outsider.headers).status_code == 404
    download = client.get(f"{path}/content", headers=member.headers)
    assert download.status_code == 200 and download.content == png_bytes()
    assert client.delete(path, headers=member.headers).status_code in (403, 404)
    assert client.delete(f"{url}/files/{fid}", headers=member.headers).status_code == 403

    def actions(actor):
        with app.state.sessions() as session:
            record = session.get(File, fid)
            return {action for action in ("view", "download", "edit", "ocr", "share")
                    if team_can(session, Principal(actor.id), record, action)}

    assert actions(outsider) == set()
    assert actions(member) == {"view", "download", "edit", "ocr"}
    path_member = f"{url}/members/{member.id}"
    assert client.patch(path_member, headers=owner.headers, json={"role": "admin"}).status_code == 204
    assert actions(member) == {"view", "download", "edit", "ocr", "share"}
    assert client.patch(path_member, headers=owner.headers, json={"role": "guest"}).status_code == 204
    assert actions(member) == {"view"}
    assert client.get(path, headers=member.headers).status_code == 200
    assert client.get(f"{path}/content", headers=member.headers).status_code in (403, 404)
    assert upload(client, member, f"{url}/upload").status_code == 403
    assert client.delete(path_member, headers=owner.headers).status_code == 204
    assert actions(member) == set()
    assert client.get(path, headers=member.headers).status_code == 404


def test_only_file_owner_can_attach_and_removal_returns_private_files(env, group):
    _, app, client = env
    url, owner, member = group
    join(client, url, owner, member)
    fid = upload(client, member).json()["id"]
    available = f"{TEAMS}/available-files"
    assert ids(client, available, owner) == []
    assert ids(client, available, member) == [fid]
    files = f"{url}/files"
    body = {"file_id": fid}
    assert client.post(files, headers=owner.headers, json=body).status_code in (403, 404)
    assert client.post(files, headers=member.headers, json=body).status_code == 201
    assert ids(client, available, member) == []
    assert ids(client, files, owner) == [fid]
    assert client.get(f"{FILES}/{fid}", headers=owner.headers).status_code == 200
    assert client.delete(f"{files}/{fid}", headers=owner.headers).status_code == 204
    assert client.get(f"{FILES}/{fid}", headers=owner.headers).status_code == 404
    assert client.post(files, headers=member.headers, json=body).status_code == 201
    second = upload(client, member, f"{url}/upload").json()["id"]
    assert client.delete(f"{url}/members/{member.id}", headers=owner.headers).status_code == 204
    assert ids(client, files, owner) == []
    assert set(ids(client, available, member)) == {fid, second}
    for file_id in (fid, second):
        assert client.get(f"{FILES}/{file_id}", headers=owner.headers).status_code == 404
        assert client.get(f"{FILES}/{file_id}/content", headers=member.headers).content == png_bytes()
        with app.state.sessions() as session:
            assert session.get(File, file_id).owner_id == member.id
            assert team_for_file(session, file_id) is None


def test_removal_revokes_old_grants_and_shares_even_after_rejoining(client, group):
    url, owner, admin = group
    join(client, url, owner, admin, "admin")
    fid = upload(client, owner, f"{url}/upload").json()["id"]
    grants = f"/api/v1/acl/files/{fid}"
    grant = client.put(grants, headers=owner.headers,
                       json={"email": admin.email, "permissions": ["view", "download"]})
    assert grant.status_code == 200, grant.text
    link = client.post("/api/v1/share", headers=admin.headers, json={"file_id": fid})
    assert link.status_code == 201, link.text
    public = f"/api/v1/share/token/{link.json()['token']}"
    assert client.get(public).status_code == 200
    assert client.delete(f"{url}/members/{admin.id}", headers=owner.headers).status_code == 204
    assert ids(client, grants, owner) == []
    assert client.get(f"{FILES}/{fid}", headers=admin.headers).status_code == 404
    assert client.get(public).status_code == 404
    denied = client.put(grants, headers=owner.headers,
                        json={"email": admin.email, "permissions": ["view"]})
    assert denied.status_code in (403, 404, 422), denied.text
    join(client, url, owner, admin, "admin")
    assert client.get(public).status_code == 404
    assert ids(client, grants, owner) == []


def test_external_grants_block_admission_and_trash_cannot_rejoin_after_removal(client, group):
    url, owner, member = group
    outsider = account(client, "outsider")
    join(client, url, owner, member)
    fid = upload(client, member).json()["id"]
    grants = f"/api/v1/acl/files/{fid}"
    grant = client.put(grants, headers=member.headers,
                       json={"email": outsider.email, "permissions": ["view"]})
    assert grant.status_code == 200, grant.text
    files = f"{url}/files"
    assert client.post(files, headers=member.headers, json={"file_id": fid}).status_code == 409
    assert ids(client, grants, member) == [grant.json()["id"]]
    assert client.delete(f"{grants}/{grant.json()['id']}", headers=member.headers).status_code == 204
    assert client.post(files, headers=member.headers, json={"file_id": fid}).status_code == 201
    assert client.delete(f"{FILES}/{fid}", headers=member.headers).status_code == 200
    assert client.delete(f"{url}/members/{member.id}", headers=owner.headers).status_code == 204
    assert client.post(f"{FILES}/{fid}/restore", headers=member.headers).status_code == 200
    assert ids(client, files, owner) == []
    assert ids(client, f"{TEAMS}/available-files", member) == [fid]
    assert client.get(f"{FILES}/{fid}", headers=owner.headers).status_code == 404


def test_demotion_revokes_pending_invitations(client, group):
    url, owner, admin = group
    target = account(client, "target")
    join(client, url, owner, admin, "admin")
    pending = invite(client, url, admin, target)
    assert client.patch(f"{url}/members/{admin.id}", headers=owner.headers,
                        json={"role": "member"}).status_code == 204
    assert ids(client, INBOX, target) == []
    assert client.post(f"{INBOX}/{pending}/accept", headers=target.headers).status_code == 404
    assert ids(client, TEAMS, target) == []


def test_member_storage_limit_rolls_back_attachment_and_upload(env, group):
    settings, app, client = env
    url, owner, member = group
    join(client, url, owner, member)
    tid = url.rsplit("/", 1)[1]
    policy = f"/api/v1/team-quota/{tid}/members/{member.id}"
    fid = upload(client, member).json()["id"]
    files = f"{url}/files"
    before = set((settings.storage_dir / "uploads").glob("*.bin"))
    limit = client.put(policy, headers=owner.headers, json={"monthly_pages": None, "storage_bytes": 0})
    assert limit.status_code == 200, limit.text
    assert client.post(files, headers=member.headers, json={"file_id": fid}).status_code == 429
    assert upload(client, member, f"{url}/upload").status_code == 429
    assert ids(client, files, owner) == []
    assert set((settings.storage_dir / "uploads").glob("*.bin")) == before
    with app.state.sessions() as session:
        assert list(session.scalars(select(File.id))) == [fid]
        assert team_for_file(session, fid) is None
    reset = client.put(policy, headers=owner.headers,
                       json={"monthly_pages": None, "storage_bytes": len(png_bytes())})
    assert reset.status_code == 200, reset.text
    assert client.post(files, headers=member.headers, json={"file_id": fid}).status_code == 201
    assert upload(client, member, f"{url}/upload").status_code == 429
    assert ids(client, files, owner) == [fid]


def test_queued_ocr_blocks_reassignment_and_member_removal_atomically(env, group):
    _, app, client = env
    if not app.state.ocr_mounted:
        pytest.skip("未挂载 OCR，无法创建真实排队作业")
    url, owner, member = group
    join(client, url, owner, member)
    tid = url.rsplit("/", 1)[1]
    files = f"{url}/files"
    membership = f"{url}/members/{member.id}"
    idle = upload(client, member, f"{url}/upload").json()["id"]
    fid = upload(client, member).json()["id"]
    body = {"file_id": fid}

    def enqueue():
        result = client.post(JOBS, headers=member.headers, json=body)
        assert result.status_code == 202, result.text
        return f"{JOBS}/{result.json()['id']}/cancel"

    cancel = enqueue()
    assert client.post(files, headers=member.headers, json=body).status_code == 409
    assert ids(client, files, owner) == [idle]
    assert client.post(cancel, headers=member.headers).status_code == 200
    assert client.post(files, headers=member.headers, json=body).status_code == 201
    cancel = enqueue()
    assert client.delete(f"{files}/{fid}", headers=member.headers).status_code == 409
    assert client.delete(membership, headers=owner.headers).status_code == 409
    with app.state.sessions() as session:
        assert member_role(session, tid, member.id) == "member"
        assert team_for_file(session, idle) == team_for_file(session, fid) == tid
    assert client.post(cancel, headers=member.headers).status_code == 200
    assert client.delete(membership, headers=owner.headers).status_code == 204
    assert ids(client, files, owner) == []
