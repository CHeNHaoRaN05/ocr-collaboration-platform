"""团队权限与变更。所有写操作共用调用者事务。"""
from sqlalchemy import column, delete, event, inspect, select, table, update
from sqlalchemy.orm import Session

from ...core.audit import audit
from ...core.errors import conflict, forbidden, not_found
from ...models import File, ShareLink, User
from ..acl.models import FileGrant
from ..ocr.lifecycle import TERMINAL
from .models import Team, TeamFile, TeamInvitation, TeamMember

MANAGERS = {"owner", "admin"}
CONTRIBUTORS = MANAGERS | {"member"}
ACTIONS = {
    "guest": {"view"},
    "member": {"view", "download", "edit", "ocr"},
    "admin": {"view", "download", "edit", "ocr", "share"},
    "owner": {"view", "download", "edit", "ocr", "share"},
}


def team_for_file(session: Session, file_id: str) -> str | None:
    return session.scalar(select(TeamFile.team_id).where(TeamFile.file_id == file_id))


@event.listens_for(FileGrant, "before_insert")
@event.listens_for(FileGrant, "before_update")
def _check_grant_membership(mapper, connection, grant):
    """ACL 由独立路由写入，在同一写事务里复核受让人的成员关系。"""
    if connection.dialect.name == "sqlite":
        connection.execute(update(File).where(File.id == grant.file_id).values(name=File.name))
    else:
        connection.scalar(select(File.id).where(File.id == grant.file_id).with_for_update())
    team_id = connection.scalar(select(TeamFile.team_id).where(
        TeamFile.file_id == grant.file_id).with_for_update())
    if team_id and not connection.scalar(select(TeamMember.user_id).where(
            TeamMember.team_id == team_id, TeamMember.user_id == grant.user_id).with_for_update()):
        raise forbidden("团队文件只能授权给当前团队成员")


def member_role(session: Session, team_id: str, user_id: str) -> str | None:
    return session.scalar(select(TeamMember.role).where(
        TeamMember.team_id == team_id, TeamMember.user_id == user_id))


def team_can(session: Session, user, file, action: str) -> bool:
    """只给出团队内的资源权限。入口处仍须与实时 RBAC 取交集。"""
    user_id = getattr(user, "user_id", None) or getattr(user, "id", None)
    if not user_id or getattr(file, "deleted_at", None) or getattr(user, "disabled", False):
        return False
    role = session.scalar(
        select(TeamMember.role)
        .join(TeamFile, TeamFile.team_id == TeamMember.team_id)
        .join(User, User.id == TeamMember.user_id)
        .where(TeamFile.file_id == file.id, TeamMember.user_id == user_id, User.disabled.is_(False))
    )
    return action in ACTIONS.get(role, ())


def require_permission(session, user, action):
    from ..rbac.service import allowed

    if not allowed(session, user, action):
        raise forbidden("当前账号没有此操作权限")


def require_member(session, team_id, user, roles=None):
    role = member_role(session, team_id, user.user_id)
    if not role:
        raise not_found()
    if roles is not None and role not in roles:
        raise forbidden("当前团队角色没有此操作权限")
    return role


def lock_team(session, team_id):
    # 在检查成员和配额前串行化本队写操作。SQLite 忽略 FOR UPDATE，
    # 因此先做一次无值变化的 UPDATE，同样适用于 MySQL。
    session.execute(update(Team).where(Team.id == team_id).values(name=Team.name),
                    execution_options={"synchronize_session": False})


def can_manage(role, target_role):
    return role == "owner" and target_role != "owner" or (
        role == "admin" and target_role in {"member", "guest"})


def check_role(role, target_role):
    if not can_manage(role, target_role):
        raise forbidden("无权管理此角色")


def check_target(target, role):
    if not target or target.disabled:
        raise not_found("用户不存在或已停用")
    if target.role == "viewer" and role != "guest":
        raise forbidden("系统只读用户只能担任访客")


def create_invitation(session, user, team_id, body):
    lock_team(session, team_id)
    role = require_member(session, team_id, user, MANAGERS)
    check_role(role, body.role)
    target = session.scalar(select(User).where(User.email == body.email.lower()))
    check_target(target, body.role)
    if member_role(session, team_id, target.id):
        raise conflict("对方已是团队成员")
    if session.scalar(select(TeamInvitation.id).where(
            TeamInvitation.team_id == team_id, TeamInvitation.user_id == target.id)):
        raise conflict("对方已有待处理邀请")
    invite = TeamInvitation(team_id=team_id, user_id=target.id, role=body.role, inviter_id=user.user_id)
    session.add(invite)
    session.flush()
    audit(session, user.user_id, "team_invited", team_id, invite_id=invite.id,
          user_id=target.id, role=body.role)
    return invite


def respond(session, user, invitation_id, *, accept):
    # 先按收件人和邀请 ID 锁定团队，防止接受、撤销与降级交错。
    target_team = select(TeamInvitation.team_id).where(
        TeamInvitation.id == invitation_id, TeamInvitation.user_id == user.user_id)
    lock_team(session, target_team.scalar_subquery())
    invite = session.get(TeamInvitation, invitation_id, with_for_update=True)
    if not invite or invite.user_id != user.user_id:
        raise not_found()
    if accept:
        inviter = session.get(User, invite.inviter_id)
        role = member_role(session, invite.team_id, invite.inviter_id)
        if not inviter or inviter.disabled or inviter.role == "viewer" or not can_manage(role, invite.role):
            raise conflict("邀请人已失去管理权限")
        check_target(session.get(User, user.user_id), invite.role)
        if member_role(session, invite.team_id, user.user_id):
            raise conflict("已经是团队成员")
        session.add(TeamMember(team_id=invite.team_id, user_id=user.user_id, role=invite.role))
    session.delete(invite)
    audit(session, user.user_id, "team_accepted" if accept else "team_declined",
          invite.team_id, invite_id=invite.id, role=invite.role)


def transfer(session, user, team_id, target_id):
    lock_team(session, team_id)
    require_member(session, team_id, user, {"owner"})
    team = session.get(Team, team_id)
    target = session.get(TeamMember, (team_id, target_id), with_for_update=True)
    if not target:
        raise not_found("请选择团队成员")
    if target.user_id == team.owner_id:
        raise conflict("对方已经是团队所有者")
    check_target(session.get(User, target.user_id), "owner")
    session.get(TeamMember, (team_id, user.user_id)).role = "admin"
    team.owner_id = target.user_id
    target.role = "owner"
    # 转让后原所有者不能再任命管理员。
    session.execute(delete(TeamInvitation).where(
        TeamInvitation.team_id == team_id, TeamInvitation.inviter_id == user.user_id,
        TeamInvitation.role == "admin"))
    audit(session, user.user_id, "team_transferred", team_id, new_owner_id=target.user_id)

# OCR 独立部署时主库可能只有历史表，不能依赖 OCR 模块已挂载。
ocr_files = table("ocr_files", column("id"), column("active_job_id"))
ocr_jobs = table("ocr_jobs", column("id"), column("file_id"), column("status"))


def require_idle(session, file_ids):
    if not file_ids:
        return
    inspector = inspect(session.connection())
    has_files = inspector.has_table("ocr_files")
    has_jobs = inspector.has_table("ocr_jobs")
    for start in range(0, len(file_ids), 400):
        batch = file_ids[start:start + 400]
        # 锁住所有镜像行（包括当前空闲的行），与入队更新 active_job_id 互斥。
        if has_files:
            active = session.scalars(select(ocr_files.c.active_job_id).where(
                ocr_files.c.id.in_(batch)).order_by(ocr_files.c.id).with_for_update())
            if any(active.all()):
                raise conflict("文件有活动识别任务，请在任务结束后重试")
        if has_jobs and session.scalar(select(ocr_jobs.c.id).where(
                ocr_jobs.c.file_id.in_(batch), ocr_jobs.c.status.not_in(TERMINAL)
        ).limit(1).with_for_update()):
            raise conflict("文件有未完成的识别任务，暂不能变更团队归属")


def require_contributor(session, user, team_id):
    lock_team(session, team_id)
    require_member(session, team_id, user, CONTRIBUTORS)
    require_permission(session, user, "view")
    require_permission(session, user, "upload")


def attach_file(session, user, team_id, file):
    from ..pool.service import attach

    if session.get(TeamFile, file.id, with_for_update=True):
        raise conflict("此文件已在团队中，请先移出")
    require_idle(session, [file.id])
    members = select(TeamMember.user_id).where(TeamMember.team_id == team_id)
    if session.scalar(select(FileGrant.id).where(
            FileGrant.file_id == file.id, FileGrant.user_id.not_in(members)).limit(1).with_for_update()):
        raise conflict("请先在协作页撤销此文件的团队外授权")
    attach(session, team_id, file)
    session.add(TeamFile(file_id=file.id, team_id=team_id))
    audit(session, user.user_id, "team_file_added", team_id, file_id=file.id)
    session.flush()


def add_existing(session, user, team_id, file_id):
    require_contributor(session, user, team_id)
    file = session.scalar(select(File).where(
        File.id == file_id, File.owner_id == user.user_id, File.deleted_at.is_(None)).with_for_update())
    if not file:
        raise not_found("只能添加自己的有效文件")
    attach_file(session, user, team_id, file)
    return file


def _detach(session, user, team_id, owner_id, file_ids):
    require_idle(session, file_ids)
    for start in range(0, len(file_ids), 400):
        batch = file_ids[start:start + 400]
        session.execute(delete(FileGrant).where(FileGrant.file_id.in_(batch)))
        session.execute(delete(ShareLink).where(
            ShareLink.file_id.in_(batch), ShareLink.owner_id != owner_id))
        session.execute(delete(TeamFile).where(
            TeamFile.team_id == team_id, TeamFile.file_id.in_(batch)))
    for file_id in file_ids:
        audit(session, user.user_id, "team_file_removed", team_id, file_id=file_id)


def detach_file(session, user, team_id, file_id):
    lock_team(session, team_id)
    role = require_member(session, team_id, user)
    file = session.scalar(select(File).join(TeamFile).where(
        File.id == file_id, TeamFile.team_id == team_id).with_for_update())
    if not file:
        raise not_found()
    if role not in MANAGERS and file.owner_id != user.user_id:
        raise forbidden("仅文件所有者或团队管理者可移出文件")
    _detach(session, user, team_id, file.owner_id, [file.id])


def change_member(session, user, team_id, target_id, new_role=None):
    from ..pool.service import forget_member

    lock_team(session, team_id)
    role = require_member(session, team_id, user, MANAGERS)
    target = session.get(TeamMember, (team_id, target_id), with_for_update=True)
    if not target:
        raise not_found()
    check_role(role, target.role)
    if new_role:
        check_role(role, new_role)
        check_target(session.get(User, target.user_id), new_role)
    team_files = select(TeamFile.file_id).where(TeamFile.team_id == team_id)
    if not new_role or (target.role in MANAGERS and new_role not in MANAGERS):
        # 删除成员与管理员降级都应取消其代表团队发出的邀请和分享。
        session.execute(delete(TeamInvitation).where(
            TeamInvitation.team_id == team_id, TeamInvitation.inviter_id == target.user_id))
        session.execute(delete(ShareLink).where(
            ShareLink.file_id.in_(team_files), ShareLink.owner_id == target.user_id),
            execution_options={"synchronize_session": False})
    if new_role:
        target.role = new_role
        audit(session, user.user_id, "team_role_changed", team_id, user_id=target.user_id, role=new_role)
        return

    # 包括回收站文件，否则恢复会重新加入原团队。
    ids = session.scalars(select(File.id).join(TeamFile).where(
        TeamFile.team_id == team_id, File.owner_id == target.user_id).order_by(File.id).with_for_update()).all()
    _detach(session, user, team_id, target.user_id, ids)
    session.execute(delete(FileGrant).where(
        FileGrant.file_id.in_(team_files), FileGrant.user_id == target.user_id),
        execution_options={"synchronize_session": False})
    forget_member(session, team_id, target.user_id)
    session.delete(target)
    audit(session, user.user_id, "team_member_removed", team_id, user_id=target.user_id, files=len(ids))
