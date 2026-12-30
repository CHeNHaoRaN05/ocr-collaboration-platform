"""Personal usage and administrator-only policy management."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ...core.database import get_session
from ...core.errors import not_found
from ...core.principal import Principal, current_user, require_admin
from ...models import QuotaPolicy, User
from . import service

router = APIRouter(prefix="/quota")


class Policy(BaseModel):
    """null 继承系统默认值，0 禁止新增用量。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    monthly_pages: int | None = Field(ge=0, le=2**31 - 1)
    storage_bytes: int | None = Field(ge=0, le=2**53 - 1)


class PolicyUpdate(Policy):
    reason: str | None = Field(default=None, max_length=200, description="选填。仅在上限变更时写入调额审计。")


@router.get("", response_model=dict)
@router.get("/", include_in_schema=False, response_model=dict)
def my_quota(request: Request, session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    """当前账号的本月 OCR 配额。"""
    return service.usage(session, user.user_id, request.app.state.settings)


@router.get("/overview", response_model=dict)
def overview(request: Request, session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    """当前账号的文件、存储和识别页数。"""
    return service.overview(session, user.user_id, request.app.state.settings)


def policy_view(session, user_id, settings):
    return {**service.overview(session, user_id, settings),
            "defaults": service.defaults(settings),
            "overrides": service.overrides(session.get(QuotaPolicy, user_id))}


@router.get("/users/{user_id}", response_model=dict)
def read_policy(user_id: str, request: Request, session: Session = Depends(get_session),
                admin: Principal = Depends(require_admin)):
    """管理员查看指定用户的配额与用量。"""
    if session.get(User, user_id) is None:
        raise not_found()
    return policy_view(session, user_id, request.app.state.settings)


@router.put("/users/{user_id}", response_model=dict)
def update_policy(user_id: str, body: PolicyUpdate, request: Request, session: Session = Depends(get_session),
                  admin: Principal = Depends(require_admin)):
    """管理员调整两项上限。已有文件和任务保留，调额不会清空用量。"""
    values = body.model_dump(include={"monthly_pages", "storage_bytes"})
    service.change_limits(session, user_id, admin.user_id, values, reason=body.reason)
    result = policy_view(session, user_id, request.app.state.settings)
    session.commit()
    return result
