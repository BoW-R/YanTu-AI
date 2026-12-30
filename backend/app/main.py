"""FastAPI 应用入口：生命周期初始化、CORS、统一错误处理与路由注册。

启动时建表、执行默认引导（管理员/默认数据源/精选链接种子，不联网）、加载既有本地知识库，
并在配置开启时启动后台定时同步调度器；错误响应统一为 {error: {code, message, details}}；
所有业务路由挂载在 /api 前缀下，未处理异常返回 500 且不泄露内部信息或密钥。
"""
from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.bootstrap import bootstrap_defaults
from app.api.routers import (
    about,
    admin,
    admin_about,
    admin_admissions,
    admin_experience,
    admin_feedback,
    admin_llm,
    admin_monitor,
    admin_runtime_config,
    admin_students,
    admin_user_analysis,
    auth,
    chat,
    crawl,
    feedback,
    health,
    help_publish,
    home,
    knowledge,
    knowledge_hub,
    mentor_sync,
    admissions,
    positioning_hub,
    profile,
    progress,
    services,
    vote_explore,
)
from app.core.config import get_settings
from app.core.errors import AppError, error_body
from app.core.perf_settings import get_perf_settings
from app.core.rate_limit import RateLimitMiddleware
from app.db.session import get_session_factory, init_db
from app.knowledge.loader import get_loader
from app.services.sync_service import start_scheduler_if_enabled, stop_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# 第三方 HTTP 客户端在 INFO/DEBUG 可能输出完整请求 URL，统一提升到 WARNING 降低凭证/参数泄露面
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

_SENSITIVE_FIELD_RE = re.compile(
    r"(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|credential|session|contact|phone|email|wechat|qq|hash)",
    re.IGNORECASE,
)


def _is_sensitive_loc(loc: Any) -> bool:
    """判断 422 错误字段路径是否属于密码/令牌/联系方式等敏感字段。"""

    if not isinstance(loc, (list, tuple)):
        parts = [str(loc)]
    else:
        parts = [str(part) for part in loc]
    return any(_SENSITIVE_FIELD_RE.search(part) for part in parts)


class _BodySizeLimitMiddleware:
    """轻量 ASGI 请求体大小限制中间件：超过上限返回 413 统一错误体，不把超大请求体读入业务层。"""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                pass
        messages: list[dict[str, Any]] = []
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message.get("type") != "http.request":
                break
            body = message.get("body", b"") or b""
            total += len(body)
            if total > self.max_bytes:
                await self._reject(send)
                return
            if not message.get("more_body", False):
                break
        index = 0

        async def replay_receive():
            nonlocal index
            if index < len(messages):
                msg = messages[index]
                index += 1
                return msg
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _reject(self, send) -> None:
        response = JSONResponse(
            status_code=413,
            content=error_body("payload_too_large", "请求体过大，请缩小内容后重试"),
        )
        await response({"type": "http"}, None, send)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """应用生命周期：建表、启动引导、强制加载知识库、按配置启动同步调度器，关闭时停止调度器。"""

    init_db()
    session = get_session_factory()()
    try:
        bootstrap_defaults(session)
    finally:
        session.close()
    get_loader().load(force=True)
    # 启动预热导师合并条目与评价映射缓存（不计入请求延迟，避免首请求集中构建）
    try:
        from app.services import mentor_review_service

        prewarm_session = get_session_factory()()
        try:
            mentor_review_service.build_review_mapping(prewarm_session)
        finally:
            prewarm_session.close()
    except Exception:  # noqa: BLE001
        logging.getLogger("yantu").warning("启动预热导师/评价映射缓存失败，已忽略")
    try:
        from app.services.crawl_service import recover_interrupted_tasks

        recover_interrupted_tasks()
    except Exception:  # noqa: BLE001
        logging.getLogger("yantu").warning("启动恢复遗留抓取任务失败，已忽略")
    try:
        from app.services.mentor_sync.job_service import recover_interrupted_jobs

        recover_interrupted_jobs()
    except Exception:  # noqa: BLE001
        logging.getLogger("yantu").warning("启动恢复遗留导师同步任务失败，已忽略")
    start_scheduler_if_enabled()
    try:
        yield
    finally:
        stop_scheduler()


def create_app() -> FastAPI:
    """创建 FastAPI 应用：配置 CORS（来源来自 `CORS_ORIGINS`）、注册统一异常处理器（AppError、422 校验错误、

    HTTP 异常、未知 500）与全部 `/api` 路由，并提供根路径说明。异常响应结构保持不变。
    """

    settings = get_settings()
    app = FastAPI(title="研途智策 API", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(_BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(RateLimitMiddleware, settings=get_perf_settings())

    # 仅当 CORS_ORIGINS 非空且全部合法时注册跨域中间件；容器部署默认空值（经 nginx 同源反代）
    cors_origins = settings.cors_origin_list
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    # 统一异常处理：业务错误、422 参数校验错误、HTTP 异常与未知 500 均保持固定错误结构
    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content=error_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError):
        details = {"errors": exc.errors()}
        return JSONResponse(status_code=422, content=error_body("validation_error", "请求参数校验失败", _safe(details)))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_request: Request, exc: StarletteHTTPException):
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        code = "not_found" if exc.status_code == 404 else "http_error"
        return JSONResponse(status_code=exc.status_code, content=error_body(code, message))

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_request: Request, exc: Exception):
        logging.getLogger("yantu").exception("未处理异常: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content=error_body("internal_error", "服务器内部错误，请稍后重试"))

    for router in (
        auth.router,
        positioning_hub.router,
        profile.router,
        home.router,
        chat.router,
        services.router,
        progress.router,
        knowledge.router,
        knowledge_hub.router,
        admissions.router,
        help_publish.router,
        feedback.router,
        about.router,
        admin.router,
        admin_admissions.router,
        admin_experience.router,
        admin_students.router,
        admin_llm.router,
        admin_feedback.router,
        admin_about.router,
        crawl.router,
        mentor_sync.router,
        admin_monitor.router,
        admin_user_analysis.router,
        admin_runtime_config.router,
        vote_explore.router,
        health.router,
    ):
        app.include_router(router, prefix="/api")

    @app.get("/")
    def root():
        return {"app": settings.app_name, "version": settings.app_version, "docs": "/docs", "health": "/api/health"}

    return app


def _safe(details: dict) -> dict:
    """清洗 ValidationError 输出：移除原始 input 回显（敏感字段统一替换为 ***），ctx 异常对象转字符串。"""

    result: dict[str, Any] = {}
    for key, value in details.items():
        if key == "errors" and isinstance(value, list):
            cleaned = []
            for err in value:
                item: dict[str, Any] = {
                    "type": err.get("type"),
                    "loc": err.get("loc"),
                    "msg": err.get("msg"),
                }
                if "input" in err:
                    item["input"] = "***" if _is_sensitive_loc(err.get("loc")) else None
                if "ctx" in err and isinstance(err["ctx"], dict):
                    item["ctx"] = {k: str(v) for k, v in err["ctx"].items()}
                cleaned.append(item)
            result[key] = cleaned
        else:
            result[key] = value
    return result


app = create_app()
