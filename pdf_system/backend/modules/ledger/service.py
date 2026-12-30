"""个人账定时巡检与管理员处置，扫描只写告警，不自动修改账户。"""
from collections import defaultdict

from sqlalchemy import select

from ...core.audit import audit
from ...core.errors import conflict, not_found
from ...models import QuotaAccount, QuotaLedger, now
from .checks import analyze, has_jobs, jobs_for
from .models import LedgerAlert, LedgerScan


def _serialize(session):
    # 先取得互斥行再开始读取，避免并发巡检使用旧快照重新打开已处理的告警。
    if session.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        stmt = insert(LedgerScan).values(id=1).on_conflict_do_nothing()
    else:
        from sqlalchemy.dialects.mysql import insert
        stmt = insert(LedgerScan).values(id=1).on_duplicate_key_update(id=1)
    session.execute(stmt)
    return session.get(LedgerScan, 1, with_for_update=True, populate_existing=True)


def _findings(session, available):
    accounts = {(r.user_id, r.month): r for r in session.scalars(select(QuotaAccount))}
    entries = defaultdict(list)
    pending = set()
    closed = set()
    stmt = select(QuotaLedger.id, QuotaLedger.user_id, QuotaLedger.month, QuotaLedger.pages,
                  QuotaLedger.reason, QuotaLedger.ref_id, QuotaLedger.created_at)
    for row in session.execute(stmt):
        entries[row.user_id, row.month].append(row)
        if row.ref_id and row.reason == "reserve":
            pending.add(row.ref_id)
        if row.ref_id and row.reason == "job_close":
            closed.add(row.ref_id)

    # 已删除的历史任务允许保留关账凭证。仅未关账的预留需要回查 OCR。
    tasks = jobs_for(session, pending - closed, available=available)
    keys = accounts.keys() | entries.keys()
    findings = []
    for key in sorted(keys):
        issues, _ = analyze(*key, accounts.get(key), entries[key], tasks, available)
        findings.extend(issues)
    return len(keys), findings


def reconcile(sessions, *, actor_id=None) -> dict[str, int]:
    """由主系统定时调用；手动触发额外记录操作者。"""
    with sessions.begin() as session:
        state = _serialize(session)
        available = has_jobs(session)
        scanned, findings = _findings(session, available)
        active = {a.active_key: a for a in session.scalars(
            select(LedgerAlert).where(LedgerAlert.active_key.is_not(None)))}
        created = remaining = 0
        for item in findings:
            existing = active.pop(item.active_key, None)
            if existing is None:
                session.add(item)
                created += 1
                remaining += 1
            elif existing.status == "open":
                remaining += 1

        for stale in active.values():
            stale.active_key = None
            if stale.status == "open":
                stale.status = "resolved"
                stale.handled_at = now()
                stale.note = "复查时原异常已消失或证据已变化，未调整账户"
                audit(session, "system", "ledger_rechecked", stale.id,
                      user_id=stale.user_id, month=stale.month, reason=stale.note)
        state.last_scan_at = now()
        result = dict(scanned=scanned, created=created, open=remaining, ocr_available=int(available))
        if actor_id:
            audit(session, actor_id, "ledger_reconciled", "ledger", **result)
        return result


def _compensate(session, alert):
    if alert.kind != "balance" or not alert.can_compensate:
        raise conflict("流水证据不足，禁止补偿。请先核查重复或异常预留")
    # 扫描只允许已关账的完整流水补偿。锁序与 worker 一致，持有账户锁后
    # 不再向上游申请任务锁。MySQL 必须使用当前读，不能复用早先的快照。
    key = (alert.user_id, alert.month)
    account = session.get(QuotaAccount, key, with_for_update=True, populate_existing=True)
    rows = session.scalars(select(QuotaLedger).where(
        QuotaLedger.user_id == alert.user_id, QuotaLedger.month == alert.month
    ).with_for_update().execution_options(populate_existing=True)).all()
    issues, target = analyze(*key, account, rows, {}, False)
    if account is None or not any(i.can_compensate and i.active_key == alert.active_key for i in issues):
        raise conflict("账户或原始流水已变化，请重新对账")
    before = dict(pages_reserved=account.pages_reserved, pages_used=account.pages_used)
    account.pages_reserved, account.pages_used = target
    account.updated_at = now()
    # 只修正月账户。重复计入差额会同时改变核算基准，导致差异仍然存在。
    session.add(QuotaLedger(user_id=alert.user_id, month=alert.month,
                            reason="compensate", pages=0, ref_id=alert.id))
    alert.active_key = None
    return dict(before=before, after=dict(pages_reserved=target[0], pages_used=target[1]))


def resolve(session, alert_id, actor_id, action, reason):
    _serialize(session)
    alert = session.get(LedgerAlert, alert_id, with_for_update=True, populate_existing=True)
    if not alert:
        raise not_found()
    status = "resolved" if action == "compensate" else "dismissed"
    if alert.status != "open":
        if (alert.status, alert.handled_by, alert.note) == (status, actor_id, reason):
            return alert
        raise conflict("告警已处理，请刷新列表")
    detail = _compensate(session, alert) if action == "compensate" else {}
    alert.status, alert.handled_by = status, actor_id
    alert.handled_at, alert.note = now(), reason
    event = "ledger_compensated" if action == "compensate" else "ledger_dismissed"
    audit(session, actor_id, event, alert.id, user_id=alert.user_id, month=alert.month,
          kind=alert.kind, ref_id=alert.ref_id, reason=reason, **detail)
    return alert
