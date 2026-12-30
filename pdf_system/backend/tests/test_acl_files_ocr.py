"""协作权限在文件管理、OCR 宿主和原生接口上的一致性。"""
from sqlalchemy import select

from .conftest import auth, pdf_bytes, png_bytes, register

API = "/api/v1"
EMAIL = "recipient@example.com"


def _upload(client, headers):
    response = client.post(f"{API}/files", headers=headers,
                           files={"file": ("sample.pdf", pdf_bytes(1), "application/pdf")})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _grant(client, owner, file_id, *actions):
    response = client.put(f"{API}/acl/files/{file_id}", headers=owner,
                          json={"email": EMAIL, "permissions": ["view", *actions]})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_collaborator_edit_does_not_grant_private_management_or_original(env):
    _, app, client = env
    owner, guest = auth(register(client)), auth(register(client, EMAIL))
    fid, other = _upload(client, owner), _upload(client, guest)
    path = f"{API}/files/{fid}"
    _grant(client, owner, fid)
    assert client.get(path, headers=guest).status_code == 200
    assert client.get(f"{path}/pages", headers=guest).status_code == 200
    assert client.patch(path, headers=guest, json={"name": "denied.pdf"}).status_code == 403
    _grant(client, owner, fid, "edit")
    assert client.patch(path, headers=guest, json={"name": "updated.pdf"}).status_code == 200
    assert client.get(path, headers=owner).json()["name"] == "updated.pdf"
    assert client.get(f"{path}/content", headers={**guest, "Range": "bytes=0-9"}).status_code == 403
    assert client.post(f"{path}/split", headers=guest, json={"name": "part", "every": 1}).status_code == 404
    assert client.post(f"{API}/files/merge", headers=guest,
                       json={"name": "merged", "file_ids": [other, fid]}).status_code == 404
    assert client.post(f"{API}/files/bulk", headers=guest,
                       json={"action": "delete", "file_ids": [other, fid]}).status_code == 404
    assert [f["id"] for f in client.get(f"{API}/files", headers=guest).json()] == [other]
    assert client.delete(path, headers=guest).status_code == 404
    assert client.delete(f"{path}/purge", headers=guest).status_code == 404
    assert client.delete(path, headers=owner).status_code == 200
    assert client.get(path, headers=guest).status_code == 404
    assert client.post(f"{path}/restore", headers=guest).status_code == 404
    assert client.post(f"{path}/restore", headers=owner).status_code == 200

    from backend.models import File
    from backend.modules.acl.models import FileGrant
    from backend.modules.teams.models import Team, TeamFile

    with app.state.sessions.begin() as session:
        team = Team(name="清理检查", owner_id=session.get(File, fid).owner_id)
        session.add(team)
        session.flush()
        session.add(TeamFile(team_id=team.id, file_id=fid))
    assert client.delete(f"{path}/purge", headers=owner).status_code == 204
    with app.state.sessions() as session:
        assert session.get(TeamFile, fid) is None
        assert session.scalar(select(FileGrant).where(FileGrant.file_id == fid)) is None


def test_native_ocr_checks_current_grant_and_charges_owner(env):
    _, app, client = env
    assert app.state.ocr_mounted
    owner, guest = auth(register(client)), auth(register(client, EMAIL))
    fid = _upload(client, owner)
    jobs = f"{API}/ocr/jobs"
    host = f"{API}/ocr-host/files/{fid}"
    native = f"{API}/ocr/files/{fid}"
    _grant(client, owner, fid)
    assert client.get(native, headers=guest).status_code == 200
    assert client.get(f"{native}/content", headers=guest).status_code == 403
    assert client.post(f"{host}/sync", headers=guest).status_code == 403
    assert client.post(jobs, headers=guest, json={"file_id": fid}).status_code == 403
    _grant(client, owner, fid, "ocr")
    response = client.post(jobs, headers=guest, json={"file_id": fid})
    assert response.status_code == 202, response.text
    jid = response.json()["id"]
    job = f"{jobs}/{jid}"
    assert client.get(f"{API}/quota", headers=owner).json()["pages_reserved"] == 1
    assert client.get(f"{API}/quota", headers=guest).json()["pages_reserved"] == 0
    assert client.get(jobs, headers=guest).json() == []
    _grant(client, owner, fid)
    assert client.get(f"{host}/jobs", headers=guest).json()["job_id"] == jid
    for suffix in ("", "/pages", "/pages/1"):
        assert client.get(job + suffix, headers=guest).status_code == 200
    assert client.get(f"{job}/export", headers=guest).status_code == 403
    assert client.patch(f"{job}/pages/1", headers=guest,
                        json={"expected_revision": 1, "blocks": []}).status_code == 403
    for suffix in ("/retry", "/cancel"):
        assert client.post(job + suffix, headers=guest).status_code == 403
    grant = _grant(client, owner, fid, "download")
    for path in (native, f"{API}/files/{fid}"):
        assert client.get(path + "/content", headers=guest).content.startswith(b"%PDF-")
    # 任务尚未生成结果，授权校验通过后应进入导出完整性检查。
    assert client.get(f"{job}/export", headers=guest).status_code == 409
    assert client.delete(f"{API}/acl/files/{fid}/{grant}", headers=owner).status_code == 204
    for path in (native, native + "/content", host + "/jobs", job, job + "/pages",
                 job + "/pages/1", job + "/pages/1/image", job + "/export"):
        assert client.get(path, headers=guest).status_code == 404, path
    assert client.post(f"{job}/cancel", headers=owner).status_code == 200


def test_owner_rbac_changes_apply_to_existing_token_and_derived_files(env):
    _, app, client = env
    assert app.state.ocr_mounted
    owner = auth(register(client))
    fid, other = _upload(client, owner), _upload(client, owner)
    from backend.models import File
    from backend.modules.rbac.models import Role, UserRole

    with app.state.sessions.begin() as session:
        role = Role(name="受限编辑", name_key="受限编辑", permissions=["view", "edit", "upload"])
        session.add(role)
        session.flush()
        session.add(UserRole(role_id=role.id, user_id=session.get(File, fid).owner_id))
    assert client.get(f"{API}/files/{fid}", headers=owner).status_code == 200
    assert client.get(f"{API}/files/{fid}/content", headers=owner).status_code == 403
    assert client.get(f"{API}/ocr/files/{fid}/content", headers=owner).status_code == 403
    assert client.post(f"{API}/files/{fid}/split", headers=owner,
                       json={"name": "part", "every": 1}).status_code == 403
    assert client.post(f"{API}/files/merge", headers=owner,
                       json={"name": "merged", "file_ids": [fid, other]}).status_code == 403
    assert client.post(f"{API}/ocr/jobs", headers=owner, json={"file_id": fid}).status_code == 403
    with app.state.sessions.begin() as session:
        session.scalar(select(Role).where(Role.name_key == "受限编辑")).permissions = []
    for path in ("/files", "/files/query", "/files/trash", "/files/folders", "/files/tags",
                 f"/files/{fid}", f"/ocr/files/{fid}", "/ocr/jobs"):
        assert client.get(API + path, headers=owner).status_code == 403, path
    assert client.post(f"{API}/files", headers=owner,
                       files={"file": ("blocked.pdf", pdf_bytes(1), "application/pdf")}).status_code == 403
    assert client.delete(f"{API}/files/{fid}", headers=owner).status_code == 403


def test_ocr_preview_is_scoped_to_job_and_export_needs_download(env):
    settings, app, client = env
    assert app.state.ocr_mounted
    owner, guest = auth(register(client)), auth(register(client, EMAIL))
    fid = _upload(client, owner)
    _grant(client, owner, fid)
    response = client.post(f"{API}/ocr/jobs", headers=owner, json={"file_id": fid})
    assert response.status_code == 202, response.text
    jid = response.json()["id"]
    path = f"{API}/ocr/jobs/{jid}"
    from ocr_service.db import File, Job, Page

    image_key = f"pages/{jid}/test-1.png"
    image = settings.storage_dir / image_key
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(png_bytes())
    with app.state.sessions.begin() as session:
        session.get(File, fid).active_job_id = None
        session.get(Job, jid).status = "succeeded"
        page = session.scalar(select(Page).where(Page.job_id == jid))
        page.status = "succeeded"
        page.result = dict(width=40, height=30, blocks=[], text="", tables=[], corrected=False,
                           coordinate_system="normalized", image_key=image_key)
    assert client.get(f"{path}/pages/1/image", headers=guest).content == image.read_bytes()
    assert client.get(f"{path}/export", headers=guest).status_code == 403
    _grant(client, owner, fid, "download")
    assert client.get(f"{path}/export", headers=guest).status_code == 200
    _grant(client, owner, fid)
    # 即使历史数据将页图误指向上传原件，预览接口也只能返回当前任务的 PNG。
    with app.state.sessions.begin() as session:
        page = session.scalar(select(Page).where(Page.job_id == jid))
        page.result = {**page.result, "image_key": session.get(File, fid).storage_key}
    assert client.get(f"{path}/pages/1/image", headers=guest).status_code == 404
