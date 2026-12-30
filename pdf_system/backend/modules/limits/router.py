"""Administrator controls for API and OCR capacity."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.audit import audit
from ...core.database import get_session
from ...core.principal import Principal, require_admin
from ..teams.models import Team
from . import service
from .models import Policy

router = APIRouter(prefix="/limits")


@router.get("")
def monitor(request: Request, session: Session = Depends(get_session),
            admin: Principal = Depends(require_admin)):
    return service.overview(session, request.app.state)


@router.put("")
def configure(body: Policy, request: Request, session: Session = Depends(get_session),
              admin: Principal = Depends(require_admin)):
    row = service.lock_policy(session)
    if body.teams:
        known = set(session.scalars(select(Team.id).where(Team.id.in_(body.teams.keys()))))
        if set(body.teams) - known:
            raise HTTPException(422, "团队不存在，请刷新策略")
    changes = body.model_dump(exclude_unset=True)
    before = row.policy
    row.policy = {**before, **changes}
    audit(session, admin.user_id, "limits_updated", "limits", before=before, after=row.policy)
    session.commit()
    return service.overview(session, request.app.state)
