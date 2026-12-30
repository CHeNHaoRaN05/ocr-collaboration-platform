"""团队、邀请和文件空间。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased, noload

from ...core.audit import audit
from ...core.database import get_session
from ...core.errors import not_found
from ...core.principal import Principal, current_user, require_editor
from ...models import File, User
from ..files.service import upload
from . import service
from .models import Team, TeamFile, TeamInvitation, TeamMember
from .schemas import AddFile, ChangeRole, CreateTeam, Invite, Transfer

router = APIRouter(prefix="/teams", tags=["团队空间"])
DB = Annotated[Session, Depends(get_session)]
Actor = Annotated[Principal, Depends(current_user)]
Editor = Annotated[Principal, Depends(require_editor)]


def _team(team, role):
    return dict(id=team.id, name=team.name, owner_id=team.owner_id, role=role)


@router.get("")
def teams(session: DB, user: Actor):
    rows = session.execute(select(Team, TeamMember.role).join(TeamMember).where(
        TeamMember.user_id == user.user_id).order_by(Team.created_at.desc(), Team.id))
    return [_team(team, role) for team, role in rows]


@router.post("", status_code=201)
def create_team(body: CreateTeam, session: DB, user: Editor):
    service.require_permission(session, user, "team_create")
    team = Team(name=body.name, owner_id=user.user_id)
    session.add(team)
    session.flush()
    session.add(TeamMember(team_id=team.id, user_id=user.user_id, role="owner"))
    audit(session, user.user_id, "team_created", team.id)
    session.commit()
    return _team(team, "owner")


def _invitations(session, condition):
    inviter = aliased(User)
    rows = session.execute(
        select(TeamInvitation, Team.name, User.email, inviter.email)
        .select_from(TeamInvitation)
        .join(Team, Team.id == TeamInvitation.team_id)
        .join(User, User.id == TeamInvitation.user_id)
        .join(inviter, inviter.id == TeamInvitation.inviter_id)
        .where(condition).order_by(TeamInvitation.created_at.desc(), TeamInvitation.id))
    return [dict(id=item.id, team_id=item.team_id, team_name=name, email=email,
                 role=item.role, inviter_email=sender) for item, name, email, sender in rows]


@router.get("/invitations")
def inbox(session: DB, user: Actor):
    return _invitations(session, TeamInvitation.user_id == user.user_id)


@router.post("/invitations/{invitation_id}/accept", status_code=204)
def accept(invitation_id: str, session: DB, user: Actor):
    service.respond(session, user, invitation_id, accept=True)
    session.commit()


@router.post("/invitations/{invitation_id}/decline", status_code=204)
def decline(invitation_id: str, session: DB, user: Actor):
    service.respond(session, user, invitation_id, accept=False)
    session.commit()


@router.get("/{team_id}/invitations")
def pending(team_id: str, session: DB, user: Actor):
    service.require_member(session, team_id, user, service.MANAGERS)
    return _invitations(session, TeamInvitation.team_id == team_id)


@router.post("/{team_id}/invitations", status_code=201)
def invite(team_id: str, body: Invite, session: DB, user: Editor):
    invitation = service.create_invitation(session, user, team_id, body)
    result = _invitations(session, TeamInvitation.id == invitation.id)[0]
    session.commit()
    return result


@router.delete("/{team_id}/invitations/{invitation_id}", status_code=204)
def revoke(team_id: str, invitation_id: str, session: DB, user: Editor):
    service.lock_team(session, team_id)
    role = service.require_member(session, team_id, user, service.MANAGERS)
    invitation = session.get(TeamInvitation, invitation_id, with_for_update=True)
    if not invitation or invitation.team_id != team_id:
        raise not_found()
    service.check_role(role, invitation.role)
    session.delete(invitation)
    audit(session, user.user_id, "team_invite_revoked", team_id, invite_id=invitation.id)
    session.commit()


@router.get("/{team_id}/members")
def members(team_id: str, session: DB, user: Actor):
    service.require_member(session, team_id, user)
    rows = session.execute(select(User, TeamMember.role).join(TeamMember).where(
        TeamMember.team_id == team_id).order_by((TeamMember.role == "owner").desc(), User.email))
    return [dict(user_id=account.id, email=account.email, display_name=account.display_name,
                 role=role, disabled=account.disabled, system_role=account.role) for account, role in rows]


@router.patch("/{team_id}/members/{user_id}", status_code=204)
def change_role(team_id: str, user_id: str, body: ChangeRole, session: DB, user: Editor):
    service.change_member(session, user, team_id, user_id, body.role)
    session.commit()


@router.delete("/{team_id}/members/{user_id}", status_code=204)
def remove_member(team_id: str, user_id: str, session: DB, user: Editor):
    service.change_member(session, user, team_id, user_id)
    session.commit()


@router.post("/{team_id}/transfer", status_code=204)
def transfer(team_id: str, body: Transfer, session: DB, user: Editor):
    service.transfer(session, user, team_id, body.user_id)
    session.commit()


def _file(record):
    return dict(id=record.id, name=record.name, owner_id=record.owner_id, size=record.size,
                page_count=record.page_count, media_type=record.media_type)


def _files(session, query):
    query = query.where(File.deleted_at.is_(None)).options(noload(File.tags)).order_by(
        File.created_at.desc(), File.id)
    return [_file(record) for record in session.scalars(query)]


@router.get("/available-files")
def available_files(session: DB, user: Actor):
    service.require_permission(session, user, "view")
    service.require_permission(session, user, "upload")
    return _files(session, select(File).outerjoin(TeamFile).where(
        File.owner_id == user.user_id, TeamFile.file_id.is_(None)))


@router.get("/{team_id}/files")
def team_files(team_id: str, session: DB, user: Actor):
    service.require_member(session, team_id, user)
    service.require_permission(session, user, "view")
    return _files(session, select(File).join(TeamFile).where(TeamFile.team_id == team_id))


@router.post("/{team_id}/files", status_code=201)
def add_file(team_id: str, body: AddFile, session: DB, user: Editor):
    record = service.add_existing(session, user, team_id, body.file_id)
    session.commit()
    return _file(record)


@router.delete("/{team_id}/files/{file_id}", status_code=204)
def remove_file(team_id: str, file_id: str, session: DB, user: Editor):
    service.detach_file(session, user, team_id, file_id)
    session.commit()


@router.post("/{team_id}/upload", status_code=201)
def upload_file(team_id: str, request: Request, file: UploadFile, session: DB, user: Editor):
    service.require_contributor(session, user, team_id)
    settings = request.app.state.settings
    record = upload(session, settings, user, file)
    path = settings.storage_dir / record.storage_key
    try:
        service.attach_file(session, user, team_id, record)
        session.commit()
    except Exception:
        # 上传服务只负责自身失败时清理；团队配额和最终提交失败也不能留下原件。
        session.rollback()
        path.unlink(missing_ok=True)
        raise
    return _file(record)
