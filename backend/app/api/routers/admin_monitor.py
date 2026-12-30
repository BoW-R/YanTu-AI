"""运营控制台监控接口（前缀 `/api/admin/monitor`，全部要求管理员 JWT）。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import CurrentAdmin, DbSession
from app.core.errors import AppError
from app.core.perf_settings import get_perf_settings
from app.db.session import get_current_database_url, get_data_revision
from app.services import monitor_service
from app.services.perf_cache import cached_json_response
from app.services.runtime_config_service import get_config_revision

router = APIRouter(prefix="/admin/monitor", tags=["admin-monitor"])


@router.get("/summary")
def monitor_summary(_admin: CurrentAdmin, db: DbSession):
    """运营监控概览 `GET /api/admin/monitor/summary`：用户数量、使用、内容、运营与配置状态。"""

    cache_key = (
        "monitor_summary",
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
    )

    def _build() -> dict:
        return monitor_service.build_summary(db)

    ttl = float(get_perf_settings().monitor_summary_cache_seconds or 0.0)
    return cached_json_response("monitor", cache_key, _build, ttl=ttl)


@router.get("/users")
def monitor_users(
    _admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None, max_length=64),
):
    """监控用户明细 `GET /api/admin/monitor/users`：返回安全字段、学籍四字段与使用计数，支持按用户名/学号/姓名检索。"""

    return monitor_service.list_users(db, page=page, page_size=page_size, q=q)


@router.get("/trends")
def monitor_trends(
    _admin: CurrentAdmin,
    db: DbSession,
    days: int = Query(default=7),
):
    """监控趋势 `GET /api/admin/monitor/trends`：仅允许 7 或 30 天。"""

    if days not in (7, 30):
        raise AppError(422, "validation_error", "days 仅允许 7 或 30")
    cache_key = (
        "monitor_trends",
        days,
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
    )

    def _build() -> dict:
        return monitor_service.build_trends(db, days=days)

    ttl = float(get_perf_settings().monitor_summary_cache_seconds or 0.0)
    return cached_json_response("monitor", cache_key, _build, ttl=ttl)
