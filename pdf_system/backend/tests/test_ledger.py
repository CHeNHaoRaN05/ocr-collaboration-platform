"""个人账务。用独立数据库验证无 OCR 挂载时的隔离、核算和处置。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, select

from backend.models import AuditLog, QuotaAccount, QuotaLedger, User, current_month, now
from backend.modules.ledger.service import reconcile
from .conftest import auth, make_env, register


ROOT = "/api/v1/ledger"
CLOSED = [("reserve", 2), ("settle_reserve", -2), ("settle_used", 2), ("job_close", 2)]
FIX = {"action": "compensate", "reason": "已逐笔核对成功页与月结记录"}
DISMISS = {"action": "dismiss", "reason": "已登记人工复查"}


@pytest.fixture
def ledger(tmp_path):
    _, app, client = make_env(tmp_path, ocr_enabled=False)
    admin = auth(register(client, "manager@example.com"))
    member = auth(register(client, "member@example.com"))
    with app.state.sessions.begin() as db:
        manager = db.scalar(select(User).where(User.email == "manager@example.com"))
        manager.role = "admin"
        uid = db.scalar(select(User.id).where(User.email == "member@example.com"))
    return app.state.sessions, client, admin, member, manager.id, uid


def _entries(db, uid, ref, entries, month=None):
    for reason, pages in entries:
        db.add(QuotaLedger(user_id=uid, month=month or current_month(),
                           ref_id=ref, reason=reason, pages=pages))


def _read(client, headers, path="", **params):
    result = client.get(ROOT + path, headers=headers, params=params)
    assert result.status_code == 200, result.text
    body = result.json()
    assert {"items", "total", "page", "page_size"} <= body.keys()
    return body


def test_scope_and_admin_actions(ledger):
    _, client, _, member, aid, _ = ledger
    for path in ("", "/changes", "/alerts"):
        assert client.get(ROOT + path).status_code == 401
    for path in ("", "/changes"):
        for target in (aid, "*"):
            response = client.get(ROOT + path, headers=member, params={"user_id": target})
            assert response.status_code == 403
    assert client.get(ROOT + "/alerts", headers=member).status_code == 403
    assert client.post(ROOT + "/reconcile", headers=member).status_code == 403
    assert client.post(f"{ROOT}/alerts/{'0' * 32}/resolve", headers=member, json=FIX).status_code == 403


def test_month_pagination_and_exact_filters_without_ocr(ledger):
    sessions, client, admin, member, aid, uid = ledger
    month = current_month()
    with sessions.begin() as db:
        db.add(QuotaAccount(user_id=uid, month=month, pages_used=2, pages_reserved=1))
        _entries(db, uid, "job-a", CLOSED)
        _entries(db, uid, "job-ab", [("reserve", 1)])
        _entries(db, uid, "older", [("reserve", 8)], "2001-01")
        _entries(db, aid, "other", [("reserve", 7)])
    first = _read(client, member, month=month, page=1, page_size=3)
    second = _read(client, member, month=month, page=2, page_size=3)
    assert first["total"] == second["total"] == 5
    assert first["page_size"] == 3 and second["page"] == 2
    rows = first["items"] + second["items"]
    assert len(rows) == len({row["id"] for row in rows}) == 5
    assert all(row["user_id"] == uid and row["job_status"] is None for row in rows)
    assert first["quota"]["pages_committed"] == 3
    assert _read(client, member, month="2001-01")["quota"] == first["quota"]
    assert _read(client, member, month="2001-01")["total"] == 1
    assert _read(client, admin, month=month)["total"] == 1
    scope = _read(client, admin, user_id="*", month=month)
    assert scope["total"] == 6 and scope["quota"] is None
    filtered = _read(client, admin, user_id=uid, reason="reserve", ref_id="job-a")
    assert filtered["total"] == 1 and filtered["items"][0]["pages"] == 2
    assert filtered["quota"] == first["quota"]
    for params in ({"page": 0}, {"page_size": 101}, {"month": "2025-13"}):
        assert client.get(ROOT, headers=member, params=params).status_code == 422


def test_policy_history_with_and_without_reason(ledger):
    sessions, client, admin, member, aid, uid = ledger
    base = {"monthly_pages": None, "storage_bytes": None}
    limits = {"monthly_pages": 35, "storage_bytes": 2**34}
    with sessions.begin() as db:
        for target in (uid, aid):
            db.add(AuditLog(actor_id=aid, action="quota_changed", resource_id=target,
                            detail={"before": limits, "after": base}, created_at=datetime(2001, 1, 2)))
    result = client.put(f"/api/v1/quota/users/{uid}", headers=admin,
                        json={**limits, "reason": "临时加额"})
    assert result.status_code == 200, result.text
    legacy = _read(client, member, "/changes", month="2001-01")
    assert legacy["total"] == 1 and legacy["items"][0]["reason"] is None
    recent = _read(client, member, "/changes", month=current_month())
    assert recent["total"] == 1
    row = recent["items"][0]
    assert row["user_id"] == uid and row["actor_id"] == aid
    assert row["before"] == base and row["after"] == limits and row["reason"] == "临时加额"
    assert _read(client, admin, "/changes", month="2001-01", user_id="*")["total"] == 2


def _snapshot(db, uid):
    return set(db.execute(select(QuotaLedger.id, QuotaLedger.month, QuotaLedger.ref_id,
                                 QuotaLedger.reason, QuotaLedger.pages, QuotaLedger.created_at)
                          .where(QuotaLedger.user_id == uid)).all())


def test_reconcile_and_concurrent_compensation_are_idempotent(ledger):
    sessions, client, admin, member, aid, uid = ledger
    month = current_month()
    with sessions.begin() as db:
        _entries(db, uid, "done", CLOSED)
        db.add(QuotaAccount(user_id=uid, month=month, pages_reserved=0, pages_used=5))
        original = _snapshot(db, uid)
    sweep = reconcile(sessions)
    assert sweep["scanned"] >= 1 and not sweep["ocr_available"]
    assert sweep["created"] == sweep["open"] == 1
    repeat = client.post(ROOT + "/reconcile", headers=admin)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["created"] == 0 and repeat.json()["open"] == 1
    alert, = _read(client, admin, "/alerts", status="open", month=month)["items"]
    assert alert["kind"] == "balance" and alert["can_compensate"]
    url = f"{ROOT}/alerts/{alert['id']}/resolve"
    assert client.post(url, headers=member, json=FIX).status_code == 403
    assert client.post(url, headers=admin, json={**FIX, "reason": ""}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(url, headers=admin, json=FIX), range(2)))
    for response in responses:
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "resolved" and body["handled_by"] == aid
        assert body["note"] == FIX["reason"]
    assert client.post(url, headers=admin, json=DISMISS).status_code == 409
    assert reconcile(sessions)["open"] == 0
    assert _read(client, admin, "/alerts", status="resolved", user_id=uid)["total"] == 1
    with sessions() as db:
        account = db.get(QuotaAccount, (uid, month))
        assert (account.pages_reserved, account.pages_used) == (0, 2)
        current = _snapshot(db, uid)
        assert original <= current and len(current) == len(original) + 1
        correction, = current - original
        assert correction.reason == "compensate" and correction.pages == 0
        event, = db.scalars(select(AuditLog).where(AuditLog.action == "ledger_compensated")).all()
        assert event.actor_id == aid and event.detail["reason"] == FIX["reason"]


def test_duplicate_and_closed_residual_reservation_cannot_be_compensated(ledger):
    sessions, client, admin, _, aid, uid = ledger
    month = current_month()
    with sessions.begin() as db:
        _entries(db, uid, "duplicate", [("reserve", 1), ("reserve", 1)])
        db.add(QuotaAccount(user_id=uid, month=month, pages_reserved=2, pages_used=0))
        _entries(db, aid, "residual", [("reserve", 3), *CLOSED[1:]])
        db.add(QuotaAccount(user_id=aid, month=month, pages_reserved=1, pages_used=2))
        history = _snapshot(db, uid) | _snapshot(db, aid)
    reconcile(sessions)
    alerts = _read(client, admin, "/alerts", status="open")["items"]
    assert {(item["user_id"], item["kind"]) for item in alerts} >= {
        (uid, "duplicate"), (aid, "reservation")}
    for item in alerts:
        assert not item["can_compensate"]
        url = f"{ROOT}/alerts/{item['id']}/resolve"
        assert client.post(url, headers=admin, json=FIX).status_code == 409
        response = client.post(url, headers=admin, json=DISMISS)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "dismissed"
    assert reconcile(sessions)["open"] == 0
    with sessions() as db:
        assert _snapshot(db, uid) | _snapshot(db, aid) == history
        assert db.get(QuotaAccount, (uid, month)).pages_reserved == 2
        assert db.get(QuotaAccount, (aid, month)).pages_reserved == 1


def test_recheck_evidence_before_fixing_a_previously_safe_balance(ledger):
    sessions, client, admin, _, _, uid = ledger
    month = current_month()
    with sessions.begin() as db:
        _entries(db, uid, "done", CLOSED)
        db.add(QuotaAccount(user_id=uid, month=month, pages_reserved=0, pages_used=5))
    reconcile(sessions)
    alert, = _read(client, admin, "/alerts", status="open")["items"]
    assert alert["can_compensate"]
    # 告警展示后又收到同一任务的重复扣款。不能仅凭旧结论覆盖账户。
    with sessions.begin() as db:
        _entries(db, uid, "done", [("settle_used", 2)])
        history = _snapshot(db, uid)
    url = f"{ROOT}/alerts/{alert['id']}/resolve"
    assert client.post(url, headers=admin, json=FIX).status_code == 409
    with sessions() as db:
        assert _snapshot(db, uid) == history
        assert db.get(QuotaAccount, (uid, month)).pages_used == 5
        assert db.scalar(select(AuditLog).where(AuditLog.action == "ledger_compensated")) is None


def test_job_evidence_and_late_settlement_without_ocr_dependencies(ledger):
    sessions, client, admin, member, _, uid = ledger
    # 在隔离测试库中模拟独立 worker 的任务表，主系统未挂载 OCR。
    jobs = Table("ocr_jobs", MetaData(), Column("id", String(32), primary_key=True),
                 Column("owner_id", String(128)), Column("status", String(24)),
                 Column("finished_at", DateTime))
    month = current_month()
    with sessions.begin() as db:
        jobs.create(db.connection())
        db.execute(jobs.insert(), [
            dict(id="waiting", owner_id=uid, status="queued", finished_at=None),
            dict(id="ended", owner_id=uid, status="failed", finished_at=now() - timedelta(minutes=5)),
        ])
        db.add(QuotaAccount(user_id=uid, month=month, pages_reserved=3, pages_used=2))
        _entries(db, uid, "already-purged", CLOSED)
        _entries(db, uid, "demo", [("job_close", 0)])
        for ref in ("waiting", "ended", "orphan"):
            _entries(db, uid, ref, [("reserve", 1)])
    assert _read(client, member, ref_id="waiting")["items"][0]["job_status"] == "queued"
    scan = reconcile(sessions)
    assert scan["ocr_available"] == 1 and scan["open"] == 2
    rows = _read(client, admin, "/alerts", status="open")["items"]
    assert {(r["kind"], r["ref_id"]) for r in rows} == {
        ("reservation", "orphan"), ("reservation", "ended")}
    with sessions.begin() as db:
        _entries(db, uid, "ended", [("release", -1), ("job_close", 0)])
        db.get(QuotaAccount, (uid, month)).pages_reserved -= 1
    assert reconcile(sessions)["open"] == 1
    resolved, = _read(client, admin, "/alerts", status="resolved")["items"]
    assert resolved["ref_id"] == "ended" and resolved["handled_by"] is None
    assert not _read(client, member, reason="compensate")["items"]
