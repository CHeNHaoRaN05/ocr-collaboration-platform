"""装配文档、协作与识别路由，共享身份校验、数据库会话和请求限流。"""
import asyncio
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI

from .core.config import Settings, get_settings, validate
from .core.database import build_engine, build_session_factory
from .modules.audit.router import router as audit_router
from .modules.auth.router import router as auth_router
from .modules.files.router import router as files_router
from .modules.ocr.mount import mount_ocr
from .modules.ocr.router import router as ocr_host_router
from .modules.quota.router import router as quota_router
from .modules.reader.router import router as reader_router
from .modules.share.router import router as share_router
from .modules.search.router import router as search_router
from .modules.acl.router import router as acl_router
from .modules.teams.router import router as teams_router
from .modules.pool.router import router as pool_router
from .modules.rbac.router import router as rbac_router
from .modules.limits.router import router as limits_router
from .modules.limits.service import install as install_limits
from .modules.ledger.router import router as ledger_router
from .modules.ledger.service import reconcile

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pdf_system")


ACCESS_TAG = "用户权限、配额、分享与审计"
FILES_TAG = "文件管理与阅读器"
OCR_TAG = "OCR、导出与检索"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    validate(settings)
    engine = build_engine(settings)
    sessions = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = asyncio.Event()

        async def reconcile_periodically():
            # Account reconciliation complements the OCR worker's per-job settlement.
            # Delay the first sweep so startup is independent of the number of accounts.
            while True:
                try:
                    await asyncio.wait_for(stop.wait(), settings.reconcile_interval_seconds)
                    return
                except asyncio.TimeoutError:
                    try:
                        await asyncio.to_thread(reconcile, sessions)
                    except Exception:
                        log.exception("Periodic quota reconciliation failed")

        task = asyncio.create_task(reconcile_periodically())
        try:
            yield
        finally:
            stop.set()
            await task
            engine.dispose()
            ocr_engine = getattr(app.state, "ocr_engine", None)
            if ocr_engine is not None:
                ocr_engine.dispose()

    app = FastAPI(
        title=settings.app_name, version="3.0.0", lifespan=lifespan,
        description="登录后用 Bearer 令牌调用。文件操作同时校验账号权限和资源授权。"
                    "超出容量或频率时返回 429，具体原因见响应正文及响应头。",
        swagger_ui_parameters={"filter": True, "displayRequestDuration": True},
    )
    app.state.settings, app.state.engine, app.state.sessions = settings, engine, sessions
    app.state.ocr_mounted = False

    @app.get("/health", tags=[ACCESS_TAG])
    def health():
        # 健康检查直接读应用状态：ocr_mounted 是挂载结果，database 只取连接串的协议部分。
        # 这个接口不执行 SQL；返回 ok 表示请求已到达应用。
        return {"status": "ok", "ocr_mounted": app.state.ocr_mounted,
                "database": settings.database_url.split("://", 1)[0]}

    # 业务接口地址由三段组成。例如 /api/v1、/auth 和 /me 拼成 GET /api/v1/auth/me。
    # 上面的 /health 直接挂在 app 上，所以访问时不用加业务前缀。
    prefix = settings.api_prefix
    app.include_router(auth_router, prefix=prefix, tags=[ACCESS_TAG])
    app.include_router(audit_router, prefix=prefix, tags=[ACCESS_TAG])
    app.include_router(quota_router, prefix=prefix, tags=[ACCESS_TAG])
    app.include_router(files_router, prefix=prefix, tags=[FILES_TAG])
    app.include_router(reader_router, prefix=prefix, tags=[FILES_TAG])
    app.include_router(search_router, prefix=prefix, tags=[OCR_TAG])
    app.include_router(share_router, prefix=prefix, tags=[ACCESS_TAG])
    app.include_router(ocr_host_router, prefix=prefix, tags=[OCR_TAG])

    for router, title in (
        (teams_router, "团队空间与成员"),
        (acl_router, "文件协作与授权"),
        (pool_router, "团队与成员配额"),
        (rbac_router, "角色与权限"),
        (ledger_router, "配额流水与对账"),
        (limits_router, "请求限流与队列"),
    ):
        app.include_router(router, prefix=prefix, tags=[title])
    install_limits(app, settings)

    # 挂载独立 OCR 模块（自带 /api/v1/ocr 路由）
    mount_ocr(app, settings, tag=OCR_TAG)
    return app
