"""团队配额与成员分配。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ...core.database import get_session
from ...core.principal import Principal, current_user
from . import service

router = APIRouter(prefix="/team-quota")


class TeamLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    monthly_pages: int = Field(ge=0, le=2**31 - 1)
    storage_bytes: int = Field(ge=0, le=2**53 - 1)
    reason: str = Field(default="", max_length=200)


class MemberLimits(BaseModel):
    """每项 null 恢复共享，0 禁止新增占用。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    monthly_pages: int | None = Field(ge=0, le=2**31 - 1)
    storage_bytes: int | None = Field(ge=0, le=2**53 - 1)
    reason: str = Field(default="", max_length=200)


@router.get("")
def list_pools(session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    return service.overview(session, user)


def _save(session, user, team_id, body, member_id=None):
    result = service.change_limits(session, user, team_id, body.model_dump(exclude={"reason"}),
                                   member_id=member_id, reason=body.reason)
    session.commit()
    return result


@router.put("/{team_id}")
def set_team(team_id: str, body: TeamLimits, session: Session = Depends(get_session),
             user: Principal = Depends(current_user)):
    return _save(session, user, team_id, body)


@router.put("/{team_id}/members/{user_id}")
def set_member(team_id: str, user_id: str, body: MemberLimits, session: Session = Depends(get_session),
               user: Principal = Depends(current_user)):
    return _save(session, user, team_id, body, user_id)
