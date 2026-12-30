"""登录主体与权限依赖（负责人：甲）。

主系统与 OCR 模块共用同一份解析逻辑：OCR 侧通过
app.dependency_overrides[ocr_current_user] 复用下面的 resolve_principal，
从而保证"用户被禁用"在主系统和 OCR 接口上同时生效。
"""
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update, or_

from ..models import File, RevokedToken, ShareLink, User, now
from .config import Settings
from .errors import forbidden, not_found
from .security import decode_token

ROLES = {"user", "viewer", "admin"}
FILE_ACTIONS = ("view", "download", "edit", "ocr", "share")

# 先提取 Authorization: Bearer 中的凭据。允许提取结果为空，由 resolve_principal 统一生成 401。
bearer = HTTPBearer(auto_error=False)


@dataclass
class Principal:
    user_id: str
    role: str = "user"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def resolve_principal(request: Request, credentials: HTTPAuthorizationCredentials | None) -> Principal:
    if credentials is None:
        raise HTTPException(401, "缺少 Bearer 令牌", headers={"WWW-Authenticate": "Bearer"})
    settings: Settings = request.app.state.settings
    try:
        # 用应用配置校验令牌签名、签发者、受众和有效期；sub 用于查用户，role 先检查取值范围。
        claims = decode_token(credentials.credentials, secret=settings.jwt_secret,
                              issuer=settings.jwt_issuer, audience=settings.jwt_audience)
        sub, role = claims["sub"], claims.get("role", "user")
        if not isinstance(sub, str) or not 1 <= len(sub) <= 128 or role not in ROLES:
            raise ValueError("invalid principal")
    except Exception:
        raise HTTPException(401, "令牌无效或已过期", headers={"WWW-Authenticate": "Bearer"})

    # 签名有效后仍需查库：账号可能刚被停用、改过密码，或者这枚令牌已被登出。
    with request.app.state.sessions() as session:
        user = session.get(User, sub)
        if user is None or user.disabled:
            raise HTTPException(401, "账号不存在或已停用")
        # 改密码后旧令牌整体失效（token_version 不匹配）
        if claims.get("tv", 0) != user.token_version:
            raise HTTPException(401, "令牌已失效，请重新登录", headers={"WWW-Authenticate": "Bearer"})
        # 单点登出 / 刷新回收的旧令牌
        if "jti" in claims and session.get(RevokedToken, claims["jti"]) is not None:
            raise HTTPException(401, "令牌已失效，请重新登录", headers={"WWW-Authenticate": "Bearer"})
        # 角色以库内为准，避免令牌里的旧角色继续生效
        return Principal(user_id=user.id, role=user.role)


def current_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
    # 路由通过 Depends(current_user) 得到包含用户 ID 和实时角色的 Principal。
    return resolve_principal(request, credentials)


def require_editor(user: Principal = Depends(current_user)) -> Principal:
    """viewer 只读。"""
    # 创建或撤销分享都复用这个依赖。账户通过角色检查后，具体文件或分享还要单独检查归属。
    if user.role == "viewer":
        raise HTTPException(403, "只读角色，无权执行写操作")
    return user


def require_admin(user: Principal = Depends(current_user)) -> Principal:
    # 管理员接口在业务函数执行前调用此依赖；普通用户即使持有有效 JWT 也会得到 403。
    if user.role != "admin":
        raise HTTPException(403, "需要管理员角色")
    return user


def require_action(session, user: Principal, action: str) -> None:
    """角色是权限上限，同样适用于文件所有者。兼容 OCR 的同字段 Principal。"""
    from ..modules.rbac.service import allowed

    if not allowed(session, user, action):
        raise forbidden("当前角色没有此操作权限")


def _resource_allows(session, file: File, user: Principal, action: str, grant) -> bool:
    if file.owner_id == user.user_id or user.role == "admin":
        return True
    if grant is not None and action in grant.permissions:
        return True
    from ..modules.teams.service import team_can

    return team_can(session, user, file, action)


def _active_grant(session, file: File, user: Principal):
    if file.owner_id == user.user_id or user.role == "admin":
        return None
    from ..modules.acl.models import FileGrant, active_grant_filters

    return session.scalar(select(FileGrant).where(
        FileGrant.file_id == file.id, *active_grant_filters(user.user_id),
    ))


def authorize_file(session, file_id: str, user: Principal, action: str) -> File:
    """资源权限取个人授权与团队权限的并集，再受实时角色限制。"""
    if action not in FILE_ACTIONS:
        raise forbidden("未知文件操作")
    file = session.get(File, file_id)
    if file is None or file.deleted_at is not None:
        raise not_found()
    # OCR 模块的 Principal 没有 is_admin 属性，统一转换为宿主类型。
    principal = Principal(user.user_id, user.role)
    grant = _active_grant(session, file, principal)
    if not _resource_allows(session, file, principal, "view", grant):
        raise not_found()
    require_action(session, principal, "view")
    if action != "view":
        require_action(session, principal, action)
        if not _resource_allows(session, file, principal, action, grant):
            raise forbidden("未获此文件的操作权限")
    return file


def file_permissions(session, file: File, user: Principal, grant=None) -> list[str]:
    """返回当前可执行动作。仅在已校验 view 的文件或有效收件列表中使用。"""
    from ..modules.rbac.service import allowed

    if grant is None:
        grant = _active_grant(session, file, user)
    return [action for action in FILE_ACTIONS
            if allowed(session, user, action) and _resource_allows(session, file, user, action, grant)]


def owned_file(session, file_id: str, user: Principal):
    """非本人资源统一 404，避免资源 ID 枚举。"""
    # 先确认文件存在且未进回收站，再核对 owner_id。管理员可以读取其他人的有效文件。
    file = session.get(File, file_id)
    if file is None or file.deleted_at is not None:
        raise not_found()
    if file.owner_id != user.user_id and user.role != "admin":
        raise not_found()
    return file


def visible_files(statement, user: Principal):
    # 返回附加权限条件的查询，供调用方继续排序和分页；软删除过滤同样适用于管理员。
    statement = statement.where(File.deleted_at.is_(None))
    if not user.is_admin:
        statement = statement.where(File.owner_id == user.user_id)
    return statement


def share_access(token: str, session, code: str | None = None, *, count_visit: bool = True) -> ShareLink:
    """分享旁路解析：凭 token（非 JWT）校验分享链接，供被分享者只读访问。

    严格不改动 resolve_principal 主路径；错误 token / 过期 / 提取码不符统一 404，
    避免泄露分享是否存在。默认递增访问计数（visit_count）；预览分页图时传
    count_visit=False，保证一次访问只计一次。
    """
    # 访客 URL 里的 token 对应 share_links.token；文件 ID 和用于撤销的分享记录 ID 是另外两个字段。
    link = session.scalar(select(ShareLink).where(ShareLink.token == token))
    if link is None:
        raise not_found()
    if link.expires_at is not None and link.expires_at <= now():
        raise not_found()
    if link.access_code is not None and link.access_code != (code or ""):
        raise not_found()
    # 获取页图只需要验证链接；只有入口请求才进入计数分支，所以翻页不会重复累计。
    if not count_visit:
        return link
    # Increment in SQL to avoid lost updates from concurrent readers.
    changed = session.execute(update(ShareLink).where(ShareLink.id == link.id,
        or_(ShareLink.expires_at.is_(None), ShareLink.expires_at > now())).values(
        visit_count=ShareLink.visit_count + 1), execution_options={"synchronize_session": False})
    # 更新条件里再次检查有效期。若没有命中一行，按链接失效处理；成功后刷新对象取得新计数。
    if changed.rowcount != 1:
        raise not_found()
    session.refresh(link)
    return link
