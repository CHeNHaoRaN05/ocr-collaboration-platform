"""注册登录业务逻辑（负责人：甲）。"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select

from ...core.audit import audit
from ...core.errors import conflict, forbidden, unauthorized
from ...models import RevokedToken, User, now
from ...core.security import (create_access_token, decode_token, hash_password,
                              verify_password)
from .schemas import ChangePasswordIn, LoginIn, RegisterIn, TokenOut


def register(session, body: RegisterIn) -> User:
    # 注册和登录使用相同的邮箱规范化方式，避免大小写或两端空白导致查到不同账号。
    email = body.email.strip().lower()
    if session.scalar(select(User).where(func.lower(User.email) == email)):
        raise conflict("该邮箱已注册")
    # 显示名为空时取邮箱前缀；数据库只保存带盐密码散列，后续登录用 verify_password 比对。
    user = User(email=email, display_name=body.display_name.strip() or email.split("@")[0],
                password_hash=hash_password(body.password))
    session.add(user)
    # flush 执行插入以取得新用户 ID，审计记录要引用该 ID；整个事务由注册路由提交。
    session.flush()
    audit(session, user.id, "user_registered", user.id)
    return user


def _issue(settings, *, user_id: str, role: str, token_version: int) -> TokenOut:
    # sub 标识用户，jti 每次签发都重新生成，token_version 对应该账号当前一批令牌的版本。
    token = create_access_token(user_id=user_id, role=role, secret=settings.jwt_secret,
                                issuer=settings.jwt_issuer, audience=settings.jwt_audience,
                                expire_minutes=settings.jwt_expire_minutes,
                                jti=uuid.uuid4().hex, token_version=token_version)
    # 配置以分钟计，TokenOut.expires_in 按秒返回，前端可用它计算到期时刻。
    return TokenOut(access_token=token, expires_in=settings.jwt_expire_minutes * 60, role=role)


def login(session, settings, body: LoginIn) -> TokenOut:
    email = body.email.strip().lower()
    user = session.scalar(select(User).where(func.lower(User.email) == email))
    # 不区分"邮箱不存在"与"密码错误"，避免账号枚举
    if user is None or user.disabled or not verify_password(body.password, user.password_hash):
        raise unauthorized("邮箱或密码不正确")
    # 凭据通过才更新统计和日志。显式登录接口在返回 TokenOut 前提交这些写入。
    user.login_count += 1
    user.last_login_at = now()
    audit(session, user.id, "user_logged_in", user.id)
    return _issue(settings, user_id=user.id, role=user.role, token_version=user.token_version)


def logout(session, settings, token: str) -> None:
    """FR-USER-03：吊销当前令牌（单点登出）。"""
    try:
        claims = decode_token(token, secret=settings.jwt_secret, issuer=settings.jwt_issuer,
                              audience=settings.jwt_audience)
    except Exception:
        return
    # 按单枚令牌的唯一编号查询吊销表；服务层对已登记的编号提前返回。
    jti = claims.get("jti")
    if not jti or session.get(RevokedToken, jti) is not None:
        return
    # JWT 的 exp 是到期时刻。数字时间戳转成项目统一保存的 UTC 时间，与吊销时刻一同写入。
    exp = claims.get("exp")
    if isinstance(exp, (int, float)):
        exp = datetime.fromtimestamp(exp, tz=timezone.utc).replace(tzinfo=None)
    session.add(RevokedToken(jti=jti, user_id=str(claims.get("sub", "")),
                             expires_at=exp, revoked_at=now()))
    audit(session, str(claims.get("sub", "")), "user_logged_out", str(claims.get("sub", "")))


def refresh(session, settings, token: str) -> TokenOut:
    """FR-USER-04：用当前有效令牌换新令牌，并吊销旧 jti。"""
    claims = decode_token(token, secret=settings.jwt_secret, issuer=settings.jwt_issuer,
                          audience=settings.jwt_audience)
    # 沿用原令牌的用户与版本，签发时生成新的 jti。角色授权仍由 principal 按用户表判断。
    sub = claims["sub"]
    role = session.get(User, sub).role
    tv = claims.get("tv", 0)
    old_jti = claims.get("jti")
    result = _issue(settings, user_id=sub, role=role, token_version=tv)
    if old_jti:
        exp = claims.get("exp")
        if isinstance(exp, (int, float)):
            exp = datetime.fromtimestamp(exp, tz=timezone.utc).replace(tzinfo=None)
        # 旧 jti 和刷新事件随路由一次提交，客户端得到的新 JWT 使用另一个编号。
        session.add(RevokedToken(jti=old_jti, user_id=sub, expires_at=exp, revoked_at=now()))
        audit(session, sub, "token_refreshed", sub)
    return result


def change_password(session, settings, user_id: str, body: ChangePasswordIn) -> TokenOut:
    """FR-USER-02：校验原密码 → 改密 → token_version 自增（全部旧令牌失效）→ 发新令牌。"""
    # 用已认证用户 ID 读密码散列。若原密码校验失败，返回 403，新密码和令牌版本均未写入。
    record = session.get(User, user_id)
    if record is None or not verify_password(body.old_password, record.password_hash):
        raise forbidden("原密码不正确")
    record.password_hash = hash_password(body.new_password)
    # 例如版本从 2 升至 3，此前各设备持有 tv=2 的令牌都会在下次请求被拒。
    record.token_version = (record.token_version or 0) + 1
    audit(session, user_id, "user_password_changed", user_id)
    return _issue(settings, user_id=record.id, role=record.role, token_version=record.token_version)


def set_disabled(session, target: User, disabled: bool, *, actor_id: str) -> User:
    """FR-USER-04：管理员禁用/解禁账号；禁用后其所有令牌立即失效（resolve_principal 拦截 disabled）。"""
    # 解禁后也不恢复停用前签发的会话。
    if disabled and not target.disabled:
        target.token_version += 1
    target.disabled = bool(disabled)
    audit(session, actor_id, "user_disabled" if disabled else "user_enabled", target.id)
    return target
