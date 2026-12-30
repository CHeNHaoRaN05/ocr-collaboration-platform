"""每次鉴权读取当前绑定。系统角色决定权限上限，资源范围由 ACL 检查。"""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.audit import audit
from ...core.errors import bad_request, conflict, not_found
from ...models.user import User
from .models import Role, UserRole
from .schemas import ACTIONS, RoleInput

if TYPE_CHECKING:
    from ...core.principal import Principal

READ_ONLY = ("view", "download")


def _effective(system_role: str, bindings: dict[str, list[str]]) -> list[str]:
    if system_role == "admin":
        return list(ACTIONS)
    if system_role not in {"user", "viewer"}:
        return []
    ceiling = READ_ONLY if system_role == "viewer" else ACTIONS
    if not bindings:
        return list(ceiling)
    granted = {action for actions in bindings.values() for action in actions}
    return [action for action in ceiling if action in granted]


def _bindings(session: Session, user_ids: list[str]) -> dict[str, dict[str, list[str]]]:
    result = defaultdict(dict)
    if user_ids:
        # 保留空权限角色以及失去引用的绑定，避免意外回落到默认全权限。
        stmt = (select(UserRole.user_id, UserRole.role_id, Role.permissions)
                .outerjoin(Role, UserRole.role_id == Role.id)
                .where(UserRole.user_id.in_(user_ids)).order_by(UserRole.role_id))
        for user_id, role_id, actions in session.execute(stmt):
            result[user_id][role_id] = actions or []
    return result


def permissions(session: Session, user: Principal | User) -> list[str]:
    if user.role == "admin":
        return list(ACTIONS)
    user_id = user.id if isinstance(user, User) else user.user_id
    if not user_id:
        return []
    return _effective(user.role, _bindings(session, [user_id])[user_id])


def allowed(session: Session, user: Principal | User, action: str) -> bool:
    """仅对约定动作授权。系统管理仍由 require_admin 独立检查。"""
    return action in ACTIONS and action in permissions(session, user)


def _member(user: User, bindings: dict[str, list[str]]) -> dict:
    return dict(id=user.id, email=user.email, display_name=user.display_name,
                disabled=user.disabled, role=user.role, role_ids=sorted(bindings),
                permissions=_effective(user.role, bindings))


def list_users(session: Session, keyword: str, page: int, page_size: int) -> dict:
    stmt = select(User)
    term = keyword.strip()
    if term:
        stmt = stmt.where(User.email.contains(term, autoescape=True)
                          | User.display_name.contains(term, autoescape=True)
                          | User.id.contains(term, autoescape=True))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    users = session.scalars(stmt.order_by(User.created_at.desc(), User.id)
                            .offset((page - 1) * page_size).limit(page_size)).all()
    bindings = _bindings(session, [user.id for user in users])
    return dict(items=[_member(user, bindings[user.id]) for user in users],
                total=total, page=page, page_size=page_size)


def _role_view(role: Role, count: int) -> dict:
    return dict(id=role.id, name=role.name, description=role.description,
                permissions=role.permissions, user_count=count)


def list_roles(session: Session) -> dict:
    counts = (select(UserRole.role_id, func.count().label("n"))
              .group_by(UserRole.role_id).subquery())
    stmt = (select(Role, counts.c.n).outerjoin(counts, counts.c.role_id == Role.id)
            .order_by(Role.name_key, Role.id))
    return {"items": [_role_view(role, count or 0) for role, count in session.execute(stmt)]}


def _begin_write(session: Session) -> None:
    # SQLite 忽略 FOR UPDATE，在首次读取前取得写锁，串行化分配、编辑与删除。
    if session.get_bind().dialect.name == "sqlite" and not session.in_transaction():
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _locked_role(session: Session, role_id: str) -> tuple[Role, int]:
    role = session.scalar(select(Role).where(Role.id == role_id).with_for_update())
    if role is None:
        raise not_found("角色不存在")
    count = session.scalar(select(func.count()).select_from(UserRole).where(UserRole.role_id == role.id))
    return role, count


def save_role(session: Session, actor_id: str, body: RoleInput, role_id: str | None = None) -> dict:
    _begin_write(session)
    if role_id is None:
        role, count = Role(), 0
        before = None
        action = "rbac_role_created"
        session.add(role)
    else:
        role, count = _locked_role(session, role_id)
        before = _role_view(role, count)
        action = "rbac_role_updated"
    role.name = body.name
    role.name_key = body.name.casefold()
    role.description = body.description
    role.permissions = body.permissions
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise conflict("角色名称已存在") from exc
    after = _role_view(role, count)
    if before != after:
        audit(session, actor_id, action, role.id, before=before, after=after)
    session.commit()
    return after


def delete_role(session: Session, actor_id: str, role_id: str) -> None:
    _begin_write(session)
    role, count = _locked_role(session, role_id)
    if count:
        raise conflict("角色仍有用户使用，请先调整这些用户的角色")
    audit(session, actor_id, "rbac_role_deleted", role.id, before=_role_view(role, count), after=None)
    session.delete(role)
    session.commit()


def assign_roles(session: Session, actor_id: str, user_id: str, role_ids: list[str]) -> dict:
    _begin_write(session)
    user = session.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise not_found("用户不存在")
    if user.role == "admin":
        raise bad_request("系统管理员不参与自定义角色分配")

    requested = set(role_ids)
    # 先核对所有目标角色，避免局部修改或拼错 ID 意外清空已有权限。
    target = {}
    if requested:
        stmt = (select(Role.id, Role.permissions).where(Role.id.in_(requested))
                .order_by(Role.id).with_for_update())
        target = {rid: actions for rid, actions in session.execute(stmt)}
        if requested != target.keys():
            raise not_found("指定的角色不存在")

    previous = _bindings(session, [user.id])[user.id]
    removed = previous.keys() - requested
    added = requested - previous.keys()
    if removed:
        session.execute(delete(UserRole).where(UserRole.user_id == user.id,
                                               UserRole.role_id.in_(removed)))
    for rid in sorted(added):
        session.add(UserRole(user_id=user.id, role_id=rid))
    if removed or added:
        audit(session, actor_id, "rbac_roles_assigned", user.id,
              before=dict(role_ids=sorted(previous), permissions=_effective(user.role, previous)),
              after=dict(role_ids=sorted(target), permissions=_effective(user.role, target)))
    session.commit()
    return _member(user, target)
