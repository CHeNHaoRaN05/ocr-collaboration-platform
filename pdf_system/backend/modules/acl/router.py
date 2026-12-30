"""指定协作者、收件列表和不传输原件的逐页预览。"""
from datetime import datetime, timezone
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from PIL.PngImagePlugin import PngInfo
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.audit import audit
from ...core.database import get_session
from ...core.errors import bad_request, conflict, forbidden, not_found
from ...core.media import MediaError, render_page, safe_path
from ...core.principal import (
    FILE_ACTIONS, Principal, authorize_file, current_user, file_permissions,
    owned_file, require_action, require_editor,
)
from ...models import File, ShareLink, User, now
from ..teams.service import member_role, team_can, team_for_file
from .models import FileGrant, active_grant_filters

router = APIRouter(prefix="/acl")


class GrantIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(min_length=3, max_length=190, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    permissions: list[Literal["view", "download", "edit", "ocr", "share"]] = Field(
        min_length=1, max_length=5
    )
    expires_at: datetime | None = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _grant_out(grant: FileGrant, email: str) -> dict:
    return dict(id=grant.id, file_id=grant.file_id, email=email, permissions=grant.permissions,
                expires_at=_iso(grant.expires_at),
                expired=grant.expires_at is not None and grant.expires_at <= now())


def _manager(session: Session, file_id: str, user: Principal) -> File:
    # share 允许生成外链。仅所有者和管理员能直接修改其他人的权限。
    record = owned_file(session, file_id, user)
    require_action(session, user, "view")
    require_action(session, user, "share")
    return record


def _invalidate_links(session: Session, file: File, grant: FileGrant, actions: list[str]) -> None:
    """撤销或收窄授权后，即使重新授权也不能恢复原来已失权的外链。"""
    recipient = session.get(User, grant.user_id)
    if recipient is None or recipient.role == "admin":
        return
    previous = set(grant.permissions)
    retained = set(actions) if grant.expires_at is None or grant.expires_at > now() else set()
    lost = previous - retained
    principal = Principal(recipient.id, recipient.role)
    links = delete(ShareLink).where(ShareLink.file_id == file.id, ShareLink.owner_id == grant.user_id)
    if "share" in lost and not team_can(session, principal, file, "share"):
        session.execute(links)
    elif "download" in lost and not team_can(session, principal, file, "download"):
        session.execute(links.where(ShareLink.allow_download.is_(True)))


@router.get("/received")
def received(session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    require_action(session, user, "view")
    rows = session.execute(
        select(FileGrant, File, User.email)
        .join(File, File.id == FileGrant.file_id)
        .join(User, User.id == File.owner_id)
        .where(File.deleted_at.is_(None), *active_grant_filters(user.user_id))
        .order_by(FileGrant.updated_at.desc(), FileGrant.id)
    )
    return [dict(file_id=file.id, name=file.name, media_type=file.media_type,
                 size=file.size, page_count=file.page_count, owner_email=email,
                 permissions=file_permissions(session, file, user, grant),
                 expires_at=_iso(grant.expires_at)) for grant, file, email in rows]


@router.get("/files/{file_id}/permissions")
def permissions(file_id: str, session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    file = authorize_file(session, file_id, user, "view")
    actions = file_permissions(session, file, user)
    owner_or_admin = user.is_admin or user.user_id == file.owner_id
    return {"permissions": actions, "can_settle": owner_or_admin,
            "can_manage": owner_or_admin and "share" in actions}


@router.get("/files/{file_id}")
def grants(file_id: str, session: Session = Depends(get_session), user: Principal = Depends(current_user)):
    file = _manager(session, file_id, user)
    rows = session.execute(select(FileGrant, User.email).join(User, User.id == FileGrant.user_id)
                           .where(FileGrant.file_id == file.id).order_by(User.email))
    return [_grant_out(grant, email) for grant, email in rows]


@router.put("/files/{file_id}")
def grant_file(file_id: str, body: GrantIn, session: Session = Depends(get_session),
               user: Principal = Depends(require_editor)):
    file = _manager(session, file_id, user)
    if "view" not in body.permissions:
        raise bad_request("文件协作必须包含查看权限")
    actions = [action for action in FILE_ACTIONS if action in body.permissions]
    for action in actions:
        require_action(session, user, action)
    expires = body.expires_at
    if expires is not None:
        if expires.tzinfo is not None:
            expires = expires.astimezone(timezone.utc).replace(tzinfo=None)
        if expires <= now():
            raise bad_request("到期时间必须晚于当前时间")
    recipient = session.scalar(select(User).where(User.email == body.email.lower(), User.disabled.is_(False)))
    if recipient is None:
        raise not_found("未找到可用的协作者账号")
    if recipient.id == file.owner_id:
        raise bad_request("不能向文件所有者重复授权")
    team_id = team_for_file(session, file.id)
    if team_id and not member_role(session, team_id, recipient.id):
        raise forbidden("团队文件只能授权给当前团队成员")

    grant = session.scalar(select(FileGrant).where(
        FileGrant.file_id == file.id, FileGrant.user_id == recipient.id).with_for_update())
    if grant is None:
        grant = FileGrant(file_id=file.id, user_id=recipient.id)
        session.add(grant)
    else:
        _invalidate_links(session, file, grant, actions)
    grant.permissions, grant.expires_at = actions, expires
    audit(session, user.user_id, "acl_granted", file.id, recipient_id=recipient.id,
          permissions=actions, expires_at=_iso(expires))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise conflict("协作记录已变化，请刷新后重试")
    return _grant_out(grant, recipient.email)


@router.delete("/files/{file_id}/{grant_id}", status_code=204)
def revoke(file_id: str, grant_id: str, session: Session = Depends(get_session),
           user: Principal = Depends(require_editor)):
    file = _manager(session, file_id, user)
    grant = session.scalar(select(FileGrant).where(
        FileGrant.id == grant_id, FileGrant.file_id == file.id).with_for_update())
    if grant is None:
        raise not_found()
    _invalidate_links(session, file, grant, [])
    audit(session, user.user_id, "acl_revoked", file.id, recipient_id=grant.user_id)
    session.delete(grant)
    session.commit()


@router.get("/files/{file_id}/pages/{page_no}")
def preview(file_id: str, page_no: int, request: Request, session: Session = Depends(get_session),
            user: Principal = Depends(current_user)):
    file = authorize_file(session, file_id, user, "view")
    if not 1 <= page_no <= file.page_count:
        raise bad_request("页码超出文档范围")
    settings = request.app.state.settings
    try:
        path = safe_path(settings.storage_dir, file.storage_key)
        image = render_page(path, file.media_type, page_no, dpi=144, max_pixels=settings.max_pixels)
    except (MediaError, OSError):
        raise bad_request("无法渲染该页")
    # 只输出按页渲染的像素，去掉原图的 EXIF、ICC 和文本块。
    with image:
        image.thumbnail((2048, 2048))
        image.info.clear()
        info = PngInfo()
        info.add_text("Software", "Document preview")
        buffer = BytesIO()
        image.save(buffer, format="PNG", pnginfo=info)
    return Response(content=buffer.getvalue(), media_type="image/png",
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
