"""月度识别配额：预留 / 结算 / 退款（负责人：甲）。

调用方只有一处——丙在 OCR 入队钩子（before_enqueue）里调用 reserve。
为了让"预留"与"建任务"原子生效，reserve 使用调用方传入的 session，不自行 commit。
"""
from datetime import datetime, timedelta

from sqlalchemy import case, func, select, update

from ...core.audit import audit
from ...core.errors import not_found, quota_exceeded
from ...models import File, QuotaAccount, QuotaLedger, QuotaPolicy, User, current_month, now


def overrides(policy):
    return {"monthly_pages": policy.monthly_pages if policy else None,
            "storage_bytes": policy.storage_bytes if policy else None}


def defaults(settings):
    return {"monthly_pages": settings.monthly_page_quota, "storage_bytes": settings.storage_quota_bytes}


def limits(session, user_id, settings, *, lock=False):
    # Write paths have already claimed the SQLite writer lock. On MySQL use
    # current reads even when an earlier file lookup opened a repeatable-read snapshot.
    policy = session.get(QuotaPolicy, user_id, with_for_update=lock, populate_existing=lock)
    result = defaults(settings)
    result.update({k: v for k, v in overrides(policy).items() if v is not None})
    return result


def change_limits(session, user_id, actor_id, values, *, reason: str | None = None):
    # Serialize first-time edits, including the case where no policy row exists.
    if session.bind.dialect.name == "sqlite":
        session.execute(update(User).where(User.id == user_id).values(token_version=User.token_version))
    if session.scalar(select(User.id).where(User.id == user_id).with_for_update()) is None:
        raise not_found()
    policy = session.get(QuotaPolicy, user_id, with_for_update=True)
    before = overrides(policy)
    if before == values:
        return
    if policy is None:
        session.add(QuotaPolicy(user_id=user_id, **values))
    elif all(value is None for value in values.values()):
        session.delete(policy)
    else:
        policy.monthly_pages, policy.storage_bytes = values["monthly_pages"], values["storage_bytes"]
    audit(session, actor_id, "quota_changed", user_id, before=before, after=values,
          reason=(reason or "").strip() or None)
    session.flush()


def check_storage(session, user_id, settings, size):
    # Called under the existing per-owner upload lock. Count retained originals
    # and derived documents once, including trash, but never OCR mirrors.
    limit = limits(session, user_id, settings, lock=True)["storage_bytes"]
    used = int(session.scalar(select(func.sum(File.size)).where(File.owner_id == user_id).with_for_update()) or 0)
    if used + size > limit:
        raise quota_exceeded(f"存储配额不足，剩余 {max(0, limit-used)} 字节，本次需要 {size} 字节。请彻底删除回收站文件或联系管理员。")


def reset_date(month):
    first = datetime.strptime(month, "%Y-%m")
    return (first + timedelta(days=32)).replace(day=1).date().isoformat()



def _account(session, user_id: str, month: str, *, lock: bool) -> QuotaAccount:
    # Dialect UPSERT serializes first-account creation, including SQLite writers.
    table = QuotaAccount.__table__
    # 同一用户每个月有一个账户。先尝试建零余额账户，已存在时沿用本月累计值。
    values = dict(user_id=user_id, month=month, pages_reserved=0, pages_used=0, updated_at=now())
    if session.bind.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        session.execute(insert(table).values(**values).on_conflict_do_nothing())
    elif session.bind.dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert
        session.execute(insert(table).values(**values).on_duplicate_key_update(user_id=user_id))
    else:
        raise RuntimeError("Quota supports SQLite and MySQL")
    statement = select(QuotaAccount).where(QuotaAccount.user_id == user_id, QuotaAccount.month == month)
    return session.scalar(statement.with_for_update().execution_options(populate_existing=True))



def _ledger(session, user_id: str, month: str, pages: int, reason: str, ref_id: str | None) -> None:
    # 每笔流水记录变动页数、原因及关联任务，可据 ref_id 对照任务的预留与结算。
    session.add(QuotaLedger(user_id=user_id, month=month, pages=pages, reason=reason, ref_id=ref_id))


def reserve(session, user_id: str, pages: int, *, ref_id: str | None, limit: int) -> None:
    """入队时预留页数；超额抛 429。必须在调用方事务内执行。"""
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 0:
        raise ValueError("pages must be a nonnegative integer")
    if pages == 0:
        return
    month = current_month()
    account = _account(session, user_id, month, lock=True)
    # 总占用 = 已预留 + 已使用。例如限额 10 页，预留 3 页、已用 5 页时，还可申请 2 页。
    if account.pages_reserved + account.pages_used + pages > limit:
        remaining = max(0, limit - account.pages_reserved - account.pages_used)
        raise quota_exceeded(f"本月 OCR 配额 {limit} 页，剩余 {remaining} 页，本次需要 {pages} 页。"
                             f"{reset_date(month)} 00:00 UTC 重置。")
    account.pages_reserved += pages
    account.updated_at = now()
    _ledger(session, user_id, month, pages, "reserve", ref_id)


def settle(session, user_id: str, pages: int, *, ref_id: str | None) -> None:
    """任务终态：把预留转为已用（只结算成功页）。"""
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 0:
        raise ValueError("pages must be a nonnegative integer")
    if pages == 0:
        return
    # 结算沿用预留发生时的月份，跨月完成也记回原来的账户。
    month = _reservation_month(session, user_id, ref_id)
    account = _account(session, user_id, month, lock=True)
    moved = min(pages, account.pages_reserved)
    if moved == 0:
        return
    # 把 moved 页由预留转为已用，总占用不变。两条一负一正的流水记录本次转移。
    account.pages_reserved -= moved
    account.pages_used += moved
    account.updated_at = now()
    _ledger(session, user_id, month, -moved, "settle_reserve", ref_id)
    _ledger(session, user_id, month, moved, "settle_used", ref_id)


def release(session, user_id: str, pages: int, *, ref_id: str | None) -> None:
    """取消/失败退款。"""
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 0:
        raise ValueError("pages must be a nonnegative integer")
    if pages == 0:
        return
    month = _reservation_month(session, user_id, ref_id)
    account = _account(session, user_id, month, lock=True)
    moved = min(pages, account.pages_reserved)
    if moved == 0:
        return
    # 释放只减少预留，已使用页数不变；release 的负数流水对应本次返还。
    account.pages_reserved -= moved
    account.updated_at = now()
    _ledger(session, user_id, month, -moved, "release", ref_id)


def usage(session, user_id: str, settings) -> dict:
    month = current_month()
    # 用用户 ID、月份这两个键读取账户；当月尚未建账时，接口对外返回零用量。
    account = session.get(QuotaAccount, (user_id, month))
    reserved = account.pages_reserved if account else 0
    used = account.pages_used if account else 0
    limit = limits(session, user_id, settings)["monthly_pages"]
    return {"month": month, "pages_reserved": reserved, "pages_used": used, "pages_committed": reserved + used,
            "pages_limit": limit, "pages_remaining": max(0, limit-reserved-used), "reset_date": reset_date(month)}


def overview(session, user_id, settings):
    count, size, trash = session.execute(select(
        func.count(case((File.deleted_at.is_(None), File.id))),
        func.sum(File.size), func.sum(case((File.deleted_at.is_not(None), File.size), else_=0))
    ).where(File.owner_id == user_id)).one()
    size = int(size or 0)
    limit = limits(session, user_id, settings)["storage_bytes"]
    # Only settlement credits represent successful pages. job_close is a marker.
    today = now().date()
    start = today - timedelta(days=6)
    day = func.date(QuotaLedger.created_at)
    rows = session.execute(select(day, func.sum(QuotaLedger.pages)).where(
        QuotaLedger.user_id == user_id, QuotaLedger.reason == "settle_used",
        QuotaLedger.created_at >= datetime.combine(start, datetime.min.time())).group_by(day))
    totals = {str(d): int(n) for d, n in rows}
    dates = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    return {"files": count, "storage_bytes": size, "trash_bytes": int(trash or 0),
            "storage_limit": limit, "storage_remaining": max(0, limit-size),
            "quota": usage(session, user_id, settings),
            "daily": [{"date": d, "pages": totals.get(d, 0)} for d in dates]}


def _reservation_month(session, user_id, ref_id):
    if ref_id is None:
        return current_month()
    month = session.scalar(select(QuotaLedger.month).where(QuotaLedger.user_id == user_id,
        QuotaLedger.ref_id == ref_id, QuotaLedger.reason == "reserve").limit(1))
    if month is None:
        raise ValueError("Reservation not found")
    return month
