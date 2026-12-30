"""Exercise real API boundaries across teams, ACL, dynamic roles, jobs and ledgers."""
from backend.models import User
from .conftest import auth, register, pdf_bytes


def test_collaborator_role_restriction_and_owner_billing(env):
    _, app, client = env
    assert app.state.ocr_mounted
    base = "/api/v1"

    def member(name):
        email = name + "@example.com"
        headers = auth(register(client, email))
        who = client.get(base + "/auth/me", headers=headers).json()
        return headers, who["id"], email

    admin, admin_id, _ = member("admin")
    owner, owner_id, _ = member("owner")
    guest, guest_id, guest_email = member("collaborator")
    with app.state.sessions.begin() as session:
        session.get(User, admin_id).role = "admin"

    def call(headers, method, path, status=200, **params):
        response = client.request(method, base + path, headers=headers, **params)
        assert response.status_code == status, (method, path, response.text)
        if status != 204 and response.headers.get("content-type", "").startswith("application/json"):
            return response.json()
        return response.content

    capabilities = call(guest, "GET", "/ocr-host/capabilities")
    assert capabilities["storage"] == "local"  # Never return host filesystem paths.
    team = call(owner, "POST", "/teams", 201, json={"name": "资料整理组"})["id"]
    invitation = call(owner, "POST", f"/teams/{team}/invitations", 201,
                      json={"email": guest_email, "role": "guest"})
    call(guest, "POST", f"/teams/invitations/{invitation['id']}/accept", 204)
    original = pdf_bytes(2)
    file = call(owner, "POST", "/files", 201, files={"file": ("inventory.pdf", original, "application/pdf")})
    fid = file["id"]
    call(owner, "POST", f"/teams/{team}/files", 201, json={"file_id": fid})
    content = f"/files/{fid}/content"
    rights = f"/acl/files/{fid}"
    assert call(guest, "GET", rights + "/pages/1").startswith(b"\x89PNG")
    call(guest, "GET", content, 403)
    call(guest, "POST", "/ocr/jobs", 403, json={"file_id": fid})
    grant = call(owner, "PUT", rights, json={"email": guest_email, "permissions": ["view", "ocr"]})
    call(guest, "GET", content, 403)
    role = call(admin, "POST", "/rbac/roles", 201, json={"name": "协作预览", "permissions": ["view"]})
    call(admin, "PUT", f"/rbac/users/{guest_id}/roles", json={"role_ids": [role["id"]]})
    call(guest, "POST", "/ocr/jobs", 403, json={"file_id": fid})
    call(admin, "PUT", f"/rbac/users/{guest_id}/roles", json={"role_ids": []})
    call(owner, "PUT", f"/team-quota/{team}/members/{owner_id}",
         json={"monthly_pages": 1, "storage_bytes": None})
    call(guest, "POST", "/ocr/jobs", 429, json={"file_id": fid})
    assert call(owner, "GET", "/quota")["pages_reserved"] == 0
    job = call(guest, "POST", "/ocr/jobs", 202, json={"file_id": fid, "pages": [1]})
    assert call(owner, "GET", "/quota")["pages_reserved"] == 1
    assert call(guest, "GET", "/quota")["pages_reserved"] == 0
    call(guest, "POST", f"/ocr/jobs/{job['id']}/cancel")
    assert call(owner, "GET", "/quota")["pages_reserved"] == 0
    movements = call(owner, "GET", "/ledger", params={"ref_id": job["id"]})
    assert sorted(row["reason"] for row in movements["items"]) == ["job_close", "release", "reserve"]
    assert call(admin, "POST", "/ledger/reconcile")["open"] == 0
    call(owner, "DELETE", rights + "/" + grant["id"], 204)
    call(guest, "POST", "/ocr/jobs", 403, json={"file_id": fid, "pages": [1]})
    assert call(guest, "GET", rights + "/permissions")["permissions"] == ["view"]
    call(owner, "DELETE", f"/teams/{team}/members/{guest_id}", 204)
    call(guest, "GET", rights + "/permissions", 404)
    assert call(owner, "GET", content) == original
