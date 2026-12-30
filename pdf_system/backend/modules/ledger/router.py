"""个人账务查询与管理员对账入口。"""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.database import get_session
from ...core.errors import forbidden, not_found
from ...core.principal import Principal, current_user, require_admin
from ...models import AuditLog, QuotaLedger, User
from ..quota.service import usage
from . import service
from .models import LedgerAlert

router = APIRouter(prefix="/ledger")


class Filters:
    def __init__(self, user_id: str | None = Query(None, min_length=1, max_length=32),
                 month: str | None = Query(None, pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$"),
                 page: int = Query(1, ge=1, le=10000000),
                 page_size: int = Query(20, ge=1, le=100)):
        self.user_id, self.month = user_id, month
        self.page, self.page_size = page, page_size

    def owner(self, user, *, default_all=False):
        target = self.user_id or ("*" if default_all else user.user_id)
        if target != user.user_id and not user.is_admin:
            raise forbidden("仅可查询本人的账务记录")
        return None if target == "*" else target

    def fetch(self, session, stmt, model):
        total = session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = session.execute(stmt.order_by(model.created_at.desc(), model.id.desc())
                               .offset((self.page - 1) * self.page_size).limit(self.page_size)).all()
        return {"total": total, "page": self.page, "page_size": self.page_size}, rows


@router.get("")
def entries(request: Request, filters: Filters = Depends(),
            reason: str | None = Query(None, min_length=1, max_length=40),
            ref_id: str | None = Query(None, min_length=1, max_length=32),
            user: Principal = Depends(current_user), session: Session = Depends(get_session)):
    owner = filters.owner(user)
    stmt = select(QuotaLedger, User.email).outerjoin(User, User.id == QuotaLedger.user_id)
    if owner is not None:
        if session.get(User, owner) is None:
            raise not_found()
        stmt = stmt.where(QuotaLedger.user_id == owner)
    if filters.month:
        stmt = stmt.where(QuotaLedger.month == filters.month)
    if reason:
        stmt = stmt.where(QuotaLedger.reason == reason)
    if ref_id:
        stmt = stmt.where(QuotaLedger.ref_id == ref_id)
    result, rows = filters.fetch(session, stmt, QuotaLedger)
    tasks = service.jobs_for(session, {r.ref_id for r, _ in rows if r.ref_id and r.reason != "compensate"})
    result["quota"] = usage(session, owner, request.app.state.settings) if owner else None
    result["items"] = [
        dict(id=r.id, user_id=r.user_id, email=email or "", month=r.month, pages=r.pages,
             reason=r.reason, ref_id=r.ref_id, created_at=r.created_at,
             job_status=tasks[r.ref_id].status if r.ref_id in tasks and
             tasks[r.ref_id].owner_id == r.user_id and r.reason != "compensate" else None)
        for r, email in rows]
    return result


def _policy(values):
    values = values or {}
    return {key: values.get(key) for key in ("monthly_pages", "storage_bytes")}


@router.get("/changes")
def changes(filters: Filters = Depends(), user: Principal = Depends(current_user),
            session: Session = Depends(get_session)):
    owner = filters.owner(user)
    stmt = (select(AuditLog, User.email).outerjoin(User, AuditLog.resource_id == User.id)
            .where(AuditLog.action == "quota_changed"))
    if owner is not None:
        stmt = stmt.where(AuditLog.resource_id == owner)
    if filters.month:
        start = datetime.strptime(filters.month, "%Y-%m")
        stmt = stmt.where(AuditLog.created_at >= start)
        if filters.month != "9999-12":
            end = datetime(start.year + start.month // 12, start.month % 12 + 1, 1)
            stmt = stmt.where(AuditLog.created_at < end)
    result, rows = filters.fetch(session, stmt, AuditLog)
    result["items"] = [
        dict(id=row.id, user_id=row.resource_id, email=email or "", actor_id=row.actor_id,
             created_at=row.created_at, before=_policy(row.detail.get("before")),
             after=_policy(row.detail.get("after")), reason=row.detail.get("reason"))
        for row, email in rows]
    return result


def _alert(row, email):
    return dict(id=row.id, user_id=row.user_id, email=email or "", month=row.month,
                ref_id=row.ref_id, kind=row.kind, message=row.message, created_at=row.created_at,
                status=row.status, can_compensate=row.status == "open" and row.can_compensate,
                handled_by=row.handled_by, handled_at=row.handled_at, note=row.note)


@router.get("/alerts")
def alerts(filters: Filters = Depends(), status: Literal["open", "resolved", "dismissed"] | None = None,
           admin: Principal = Depends(require_admin), session: Session = Depends(get_session)):
    owner = filters.owner(admin, default_all=True)
    stmt = select(LedgerAlert, User.email).outerjoin(User, LedgerAlert.user_id == User.id)
    if owner is not None:
        stmt = stmt.where(LedgerAlert.user_id == owner)
    if filters.month:
        stmt = stmt.where(LedgerAlert.month == filters.month)
    if status:
        stmt = stmt.where(LedgerAlert.status == status)
    result, rows = filters.fetch(session, stmt, LedgerAlert)
    result["items"] = [_alert(row, email) for row, email in rows]
    return result


@router.post("/reconcile")
def reconcile(request: Request, admin: Principal = Depends(require_admin)):
    return service.reconcile(request.app.state.sessions, actor_id=admin.user_id)


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["dismiss", "compensate"]
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("请填写处置理由")
        return value.strip()


@router.post("/alerts/{alert_id}/resolve")
def resolve(alert_id: str, body: Resolution, admin: Principal = Depends(require_admin),
            session: Session = Depends(get_session)):
    row = service.resolve(session, alert_id, admin.user_id, body.action, body.reason)
    result = _alert(row, session.scalar(select(User.email).where(User.id == row.user_id)))
    session.commit()
    return result
