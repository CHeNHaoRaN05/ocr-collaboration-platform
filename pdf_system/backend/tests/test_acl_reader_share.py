"""文件授权变化后，旧登录态、个人标注和已经发出的访客链接均须重新鉴权。"""
from collections import OrderedDict
from datetime import timedelta

import pytest
from sqlalchemy import select

from .conftest import auth, pdf_bytes, register


@pytest.fixture
def collaboration(client, monkeypatch):
    from backend.modules.share import throttle

    # 各用例独立计数，避免耗尽其他测试共用的 testclient 访客额度。
    monkeypatch.setattr(throttle, "_windows", OrderedDict())
    owner = auth(register(client))
    member = auth(register(client, "member@example.com"))
    response = client.post("/api/v1/files", headers=owner,
                           files={"file": ("private.pdf", pdf_bytes(1), "application/pdf")})
    assert response.status_code == 201, response.text
    fid = response.json()["id"]

    def grant(*permissions):
        response = client.put(f"/api/v1/acl/files/{fid}", headers=owner,
                              json={"email": "member@example.com", "permissions": list(permissions)})
        assert response.status_code == 200, response.text
        return response.json()["id"]

    return owner, member, fid, grant


@pytest.mark.parametrize("path,payload", [
    ("bookmarks", {"page_no": 1, "title": "个人书签"}),
    ("annotations", {"page_no": 1, "text": "个人批注"}),
])
def test_private_reader_records_recheck_edit(client, collaboration, path, payload):
    owner, member, fid, grant = collaboration
    url = f"/api/v1/files/{fid}/reader/{path}"
    grant("view")
    assert client.get(url, headers=member).json() == []
    assert client.post(url, headers=member, json=payload).status_code == 403
    grant("view", "edit")
    created = client.post(url, headers=member, json=payload)
    assert created.status_code == 201, created.text
    item = f"{url}/{created.json()['id']}"
    assert client.get(url, headers=owner).json() == []
    assert client.delete(item, headers=owner).status_code == 404
    gid = grant("view")
    assert client.delete(item, headers=member).status_code == 403
    assert client.get(url, headers=member).json() == [created.json()]
    assert client.delete(f"/api/v1/acl/files/{fid}/{gid}", headers=owner).status_code == 204
    assert client.get(url, headers=member).status_code == 404
    assert client.delete(item, headers=member).status_code == 404


def test_no_download_through_share_and_no_access_after_revocation(client, collaboration):
    owner, member, fid, grant = collaboration
    body = {"file_id": fid, "allow_download": False}
    grant("view")
    assert client.post("/api/v1/share", headers=member, json=body).status_code == 403
    gid = grant("view", "share")
    # 默认 allow_download=True 也必须拦截。
    assert client.post("/api/v1/share", headers=member, json={"file_id": fid}).status_code == 403
    created = client.post("/api/v1/share", headers=member, json=body)
    assert created.status_code == 201, created.text
    link = created.json()
    url = f"/api/v1/share/token/{link['token']}"
    meta = client.get(url)
    assert meta.status_code == 200 and meta.json()["id"] == fid
    assert "storage_key" not in meta.json() and "no-store" in meta.headers["cache-control"]
    assert client.get(f"{url}/pages/1").content.startswith(b"\x89PNG\r\n\x1a\n")
    assert client.delete(f"/api/v1/acl/files/{fid}/{gid}", headers=owner).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(f"{url}/pages/1").status_code == 404
    assert client.get("/api/v1/share", headers=member).json() == []
    detail = f"/api/v1/share/{link['id']}"
    assert client.get(detail, headers=member).status_code == 404
    assert client.get(f"{detail}/stats", headers=member).status_code == 404
    grant("view", "share")
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("change", ["downgrade", "expired", "disabled"])
def test_existing_download_link_rechecks_issuer(env, collaboration, change):
    from backend.models import User, now
    from backend.modules.acl.models import FileGrant

    _, app, client = env
    _, member, fid, grant = collaboration
    gid = grant("view", "share", "download")
    created = client.post("/api/v1/share", headers=member, json={"file_id": fid})
    assert created.status_code == 201, created.text
    url = f"/api/v1/share/token/{created.json()['token']}"
    assert client.get(url).content.startswith(b"%PDF")
    if change == "downgrade":
        grant("view", "share")
    else:
        with app.state.sessions.begin() as session:
            if change == "expired":
                session.get(FileGrant, gid).expires_at = now() - timedelta(minutes=1)
            else:
                session.scalar(select(User).where(User.email == "member@example.com")).disabled = True
    assert client.get(url).status_code == 404
    assert client.get(f"{url}/pages/1").status_code == 404


def test_document_search_requires_current_view(env, collaboration):
    _, app, client = env
    if not app.state.ocr_mounted:
        pytest.skip("OCR 索引未挂载")
    from backend.models import File
    from ocr_service.db import Job, TextIndex

    owner, member, fid, grant = collaboration
    with app.state.sessions.begin() as session:
        job = Job(file_id=fid, owner_id=session.get(File, fid).owner_id, generation=1,
                  options={}, status="succeeded")
        session.add(job)
        session.flush()
        session.add(TextIndex(file_id=fid, page_no=1, job_id=job.id, revision=1, content="项目草稿"))

    def hits():
        result = client.get("/api/v1/search", params={"q": "草稿", "file_id": fid}, headers=member)
        assert result.status_code == 200, result.text
        return result.json()["items"]

    assert hits() == []
    gid = grant("view")
    assert [item["file_id"] for item in hits()] == [fid]
    assert client.delete(f"/api/v1/acl/files/{fid}/{gid}", headers=owner).status_code == 204
    assert hits() == []
