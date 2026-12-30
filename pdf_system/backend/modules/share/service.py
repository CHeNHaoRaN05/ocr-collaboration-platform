"""分享与协作服务（负责人：甲，FR-SHR-01/02/03）。

设计要点：
· 分享不复制文件实体，被分享者只读；owner 用 JWT 管理，被分享者凭 token 旁路访问。
· 旁路访问走 core.principal.share_access，不改 resolve_principal 主路径。
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select

from ...core.audit import audit
from ...core.errors import bad_request, not_found
from ...core.principal import Principal, authorize_file
from ...models import File, ShareLink, User, now


def _authorize_share(session, user: Principal, file_id: str, allow_download: bool) -> File:
    """转分享不得授予发起人自己没有的读取或下载权限。"""
    # authorize_file 校验任意动作时都会先校验 view。
    record = authorize_file(session, file_id, user, "share")
    if allow_download:
        authorize_file(session, file_id, user, "download")
    return record


def create_share(session, user, *, file_id: str, expires_at: datetime | None,
                 access_code: str | None, allow_download: bool, expires_in_days: int | None = None) -> ShareLink:
    _authorize_share(session, user, file_id, allow_download)
    current = now()
    # 相对期限从本次创建时刻起算；省略两种期限时默认 7 天。外部请求由 ShareCreate 先检查两者互斥。
    if expires_in_days is not None or expires_at is None:
        if expires_in_days is not None and expires_in_days not in {1, 7, 30}:
            raise bad_request("有效期只允许1、7或30天")
        expires_at = current + timedelta(days=expires_in_days or 7)
    elif expires_at.tzinfo is None:
        raise bad_request("绝对有效期必须包含时区Z或偏移")
    elif expires_at.tzinfo is not None:
        # 绝对时间先换到 UTC，再按库内约定去掉时区标志，与 current 用同一口径比较。
        expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
    if expires_at <= current:
        raise bad_request("expires_at_must_be_future")
    # 两种输入最终都走同一硬上限；即使指定绝对日期，也只能设在未来 30 天内。
    if expires_at > current + timedelta(days=30):
        raise bad_request("分享有效期不得超过30天")
    if access_code and (not access_code.isascii() or not access_code.isalnum() or len(access_code) > 32):
        raise bad_request("提取码只允许1至32位字母和数字")
    # 记录保存文件引用和分享策略。owner_id 取实际创建分享的人，管理员代建时也按操作者记。
    link = ShareLink(file_id=file_id, owner_id=user.user_id, expires_at=expires_at,
                     access_code=access_code, allow_download=allow_download)
    session.add(link)
    # 先 flush 取得分享 ID，以便 share_created 的 resource_id 指向新链接，detail.file_id 指向原件。
    session.flush()
    audit(session, user.user_id, "share_created", link.id, file_id=file_id)
    return link


def _owner_link(session, user, share_id: str) -> ShareLink:
    # 管理动作按分享记录主键查找；存在但不归本人且没有管理员权限，也统一返回 404。
    link = session.get(ShareLink, share_id)
    if link is None or (link.owner_id != user.user_id and not user.is_admin):
        raise not_found()
    _authorize_share(session, user, link.file_id, link.allow_download)
    return link


def list_shares(session, user) -> list[ShareLink]:
    # 分享列表限定为本人创建，再按创建时间倒序，从最近创建的链接开始展示。
    statement = (select(ShareLink).where(ShareLink.owner_id == user.user_id)
                 .order_by(ShareLink.created_at.desc()))
    # 响应含完整 token 和提取码，权限收回后不再返回相应凭证。
    visible = []
    permitted = {}
    for link in session.scalars(statement):
        key = (link.file_id, link.allow_download)
        if key not in permitted:
            try:
                _authorize_share(session, user, *key)
            except HTTPException as error:
                if error.status_code not in (403, 404):
                    raise
                permitted[key] = False
            else:
                permitted[key] = True
        if permitted[key]:
            visible.append(link)
    return visible


def get_share(session, user, share_id: str) -> ShareLink:
    return _owner_link(session, user, share_id)


def cancel_share(session, user, share_id: str) -> None:
    """FR-SHR-02：取消分享 = 删除分享链接行。"""
    link = _owner_link(session, user, share_id)
    # 删除 share_links 行使旧 token 下次查不到；原件和此前已提交的审计事件仍保留。
    session.delete(link)
    audit(session, user.user_id, "share_revoked", share_id)


def share_stats(session, user, share_id: str) -> ShareLink:
    """FR-SHR-03：访问统计数据源（visit_count 等）。"""
    return _owner_link(session, user, share_id)


def shared_file(session, link: ShareLink) -> File:
    """每次访客访问（包括翻页）都按发起者的实时身份和文件权限复查。"""
    creator = session.get(User, link.owner_id)
    if creator is None or creator.disabled:
        raise not_found()
    principal = Principal(user_id=creator.id, role=creator.role)
    try:
        return _authorize_share(session, principal, link.file_id, link.allow_download)
    except HTTPException as error:
        if error.status_code not in (401, 403, 404):
            raise
        raise not_found() from None
