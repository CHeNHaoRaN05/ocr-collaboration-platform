from datetime import date, datetime, time, timedelta
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, func
from pydantic import BaseModel
from ...core.pagination import PageResult
from sqlalchemy.orm import Session
from ...core.database import get_session
from ...core.principal import Principal, require_admin
from ...models.audit import AuditLog
from ...core.errors import bad_request

router = APIRouter(prefix="/audit")


class AuditOut(BaseModel):
    # 查询端展示事件摘要。数据库里的 detail 保存业务附加值；若要核对这些值，需要查看 AuditLog 记录。
    id: str
    actor_id: str
    action: str
    resource_id: str | None
    created_at: datetime


@router.get("", response_model=PageResult[AuditOut] | list[AuditOut], openapi_extra={"x-permission": "admin"})
def listing(envelope: bool = False, actor_id: str | None = Query(None, max_length=128), action: str | None = Query(None, max_length=40),
            date_from: date | None = None, date_to: date | None = None,
            limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=1_000_000),
            session: Session = Depends(get_session), admin: Principal = Depends(require_admin)):
    # FastAPI 已校验管理员身份和查询参数。先构造查询，实际执行在下面的计数和分页步骤。
    statement = select(AuditLog)
    # actor_id 是执行动作的人，action 是事件名称（如 share_created）。两项都传时条件同时生效。
    if actor_id:
        statement = statement.where(AuditLog.actor_id == actor_id)
    if action:
        statement = statement.where(AuditLog.action == action)
    if date_from and date_to and date_from > date_to:
        raise bad_request("开始日期不能晚于结束日期")
    # 结束日会在下面加一天；先排除最大日期，避免计算次日时溢出。
    if date_to == date.max:
        raise bad_request("结束日期必须早于 9999-12-31")
    if date_from:
        # 从开始日零点算起。结束边界取次日零点并使用严格小于，能够包含结束日全天。
        statement = statement.where(AuditLog.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        statement = statement.where(AuditLog.created_at < datetime.combine(date_to + timedelta(days=1), time.min))
    # 先对全部匹配记录计数，再为 items 应用 limit 和 offset；total 表示所有页的匹配条数。
    total = session.scalar(select(func.count()).select_from(statement.subquery()))
    # 时间相同的事件再按主键排序，使固定数据集的相邻分页有确定顺序。
    rows = session.scalars(statement.order_by(AuditLog.created_at.desc(), AuditLog.id).limit(limit).offset(offset))
    items = [dict(id=row.id, actor_id=row.actor_id, action=row.action, resource_id=row.resource_id,
                 created_at=row.created_at) for row in rows]

    # envelope=true 返回含 total 等元数据的对象；默认返回当前页的事件数组。
    return {"items": items, "total": total, "limit": limit, "offset": offset} if envelope else items
