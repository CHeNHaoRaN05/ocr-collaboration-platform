"""分享与协作端点（负责人：甲，FR-SHR-01/02/03）。

owner 侧（需 JWT）：创建 / 列表 / 详情 / 取消 / 统计。
被分享者侧（旁路 token，无需 JWT）：GET /share/token/{token} 只读访问。
"""
import io

from fastapi import APIRouter, Depends, Query, Request, HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session

from ...core.database import get_session
from ...core.errors import bad_request
from ...core.media import MediaError, render_page, safe_path
from ...core.principal import Principal, current_user, share_access, require_editor
from ...models import ShareLink, now
from . import service, throttle
from ...core.audit import audit
from .schemas import ShareCreate, ShareOut, ShareStats

router = APIRouter(prefix="/share")


def _out(link: ShareLink, base_url: str) -> ShareOut:
    # id 用于管理、撤销这条分享，file_id 定位原件，token 拼入访客地址。expired 按响应时刻计算。
    return ShareOut(id=link.id, file_id=link.file_id, token=link.token,
                    share_url=f"{base_url}api/v1/share/token/{link.token}",
                    expires_at=link.expires_at, expired=bool(link.expires_at and link.expires_at <= now()), access_code=link.access_code,
                    allow_download=link.allow_download, visit_count=link.visit_count,
                    created_at=link.created_at)


# ---- owner 侧（需 JWT）----


@router.post("", status_code=201, response_model=ShareOut)
@router.post("/", status_code=201, response_model=ShareOut, include_in_schema=False)
def create(body: ShareCreate, request: Request, session: Session = Depends(get_session),
          user: Principal = Depends(require_editor)):
    # create_share 还要检查分享、查看及可选下载权限，以及有效期和提取码。
    link = service.create_share(session, user, file_id=body.file_id, expires_at=body.expires_at,
                                access_code=body.access_code, allow_download=body.allow_download, expires_in_days=body.expires_in_days)
    # 一次提交让新链接和 share_created 事件同时生效；201 响应返回管理详情与后端访问地址。
    session.commit()
    return _out(link, str(request.base_url))


@router.get("", response_model=list[ShareOut])
@router.get("/", response_model=list[ShareOut])
def list_shares(request: Request, session: Session = Depends(get_session),
                user: Principal = Depends(current_user)):
    # 列表按登录者 ID 查自己创建的分享，逐项补齐 URL 和过期标记；管理员调用列表时也沿用该范围。
    return [_out(link, str(request.base_url)) for link in service.list_shares(session, user)]


@router.get("/{share_id}", response_model=ShareOut)
def detail(share_id: str, request: Request, session: Session = Depends(get_session),
           user: Principal = Depends(current_user)):
    # 路径参数是管理用的 share_id。服务允许创建者或管理员查询，其他登录者得到 404。
    return _out(service.get_share(session, user, share_id), str(request.base_url))


@router.delete("/{share_id}", status_code=204)
def cancel(share_id: str, session: Session = Depends(get_session),
           user: Principal = Depends(require_editor)):
    # 先检查写权限和链接归属，再删分享记录并提交撤销事件。原文件继续保存在文件库中。
    service.cancel_share(session, user, share_id)
    session.commit()


@router.get("/{share_id}/stats", response_model=ShareStats)
def stats(share_id: str, session: Session = Depends(get_session),
          user: Principal = Depends(current_user)):
    # 统计复用链接归属检查，访问次数来自 share_links.visit_count。读取统计本身不会使次数增加。
    link = service.share_stats(session, user, share_id)
    return ShareStats(id=link.id, file_id=link.file_id, visit_count=link.visit_count,
                      allow_download=link.allow_download, expires_at=link.expires_at,
                      created_at=link.created_at)


# ---- 被分享者侧（旁路 token，无需 JWT）----


@router.get("/token/{token}")
def view_token(token: str, request: Request, response: Response, code: str | None = Query(default=None, max_length=32),
               session: Session = Depends(get_session)):
    """FR-SHR：被分享者凭 token 只读访问；错误/过期/提取码不符统一 404。"""
    # 公开入口按客户端来源限流；允许进入后才校验分享凭证和可选的提取码。
    client = request.client.host if request.client else "unknown"
    if not throttle.allow(client):
        raise HTTPException(429, "分享访问过于频繁，请稍后重试", headers={"Retry-After": "60"})
    try:
        # share_access 先验证并暂增访问次数，shared_file 再确认原文件仍存在且可访问。
        link = share_access(token, session, code)
        record = service.shared_file(session, link)
    except HTTPException:
        # 文件检查也可能失败，先撤回本次暂增的计数，再单独提交 guest 的拒绝事件。
        session.rollback()
        audit(session, "guest", "share_denied", "0" * 32)
        session.commit()
        raise
    # 成功事件的资源 ID 是原文件 ID。日志和计数在发送响应内容前提交，反映的是通过入口检查。
    audit(session, "guest", "share_access", record.id)
    session.commit()  # 递增访问计数
    if link.allow_download:
        try:
            # 允许下载时按数据库里的 storage_key 定位原件，用文件记录的名称和媒体类型构造响应。
            path = safe_path(request.app.state.settings.storage_dir, record.storage_key)
        except MediaError:
            raise bad_request("invalid_storage_key")
        return FileResponse(path, media_type=record.media_type, filename=record.name,
                            content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff",
                                     "Cache-Control": "private, no-store"})
    # 不允许下载：仅返回元数据，供前端只读预览
    response.headers["Cache-Control"] = "private, no-store"
    return {"id": record.id, "name": record.name, "media_type": record.media_type,
            "page_count": record.page_count, "size": record.size}


@router.get("/token/{token}/pages/{page_no}")
def view_token_page(token: str, page_no: int, request: Request,
                    code: str | None = Query(default=None, max_length=32),
                    session: Session = Depends(get_session)):
    """FR-SHR-04：禁止下载时游客仍可只读浏览——按页渲染成图片，不暴露原文件。

    一次浏览可能翻多页，因此这里不重复累加 visit_count。
    """
    client = request.client.host if request.client else "unknown"
    if not throttle.allow(client):
        raise HTTPException(429, "分享访问过于频繁，请稍后重试", headers={"Retry-After": "60"})
    # 分页请求也验证提取码和到期时间，但传 count_visit=False；同一次预览翻页只消耗请求额度。
    link = share_access(token, session, code, count_visit=False)
    record = service.shared_file(session, link)
    settings = request.app.state.settings
    if record.media_type != "application/pdf":
        raise HTTPException(415, "仅 PDF 分享支持分页预览")
    # 客户端页码从 1 开始，必须落在实际页数范围内；超出范围在渲染前返回 422。
    if page_no < 1 or page_no > record.page_count:
        raise HTTPException(422, "页码超出文档范围")
    try:
        path = safe_path(settings.storage_dir, record.storage_key)
        # 将这一个 PDF 页面按 144 DPI 渲染，像素上限取应用配置；页码到库索引的换算在 render_page 内完成。
        image = render_page(path, record.media_type, page_no, dpi=144,
                            max_pixels=settings.max_pixels)
    except MediaError as error:
        raise bad_request(str(error))
    # 将渲染结果写入内存缓冲区，再以 image/png 返回，浏览器可直接把响应当页图显示。
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Response(content=buffer.getvalue(), media_type="image/png",
                    headers={"X-Content-Type-Options": "nosniff",
                             "Cache-Control": "private, no-store"})
