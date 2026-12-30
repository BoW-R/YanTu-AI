"""健康检查路由（不暴露任何密钥或凭据）。"""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.api.deps import DbSession
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.knowledge.loader import get_loader

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: DbSession):
    """健康检查接口 `GET /api/health`（无需登录，供 Docker/脚本探活）。


    探测数据库 `SELECT 1` 与知识库加载状态，返回 `{status, db, knowledge{loaded, invalid_entries, counts}, llm{configured, provider}, version}`；
    数据库异常时 `status=degraded`，任何情况下都不返回密钥或凭据。
    """

    settings = get_settings()
    db_status = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        db_status = "error"
    loader = get_loader()
    provider = "openai_compatible" if settings.llm_configured else "disabled"
    return {
        "status": "ok" if db_status == "ok" else "degraded",
        "db": db_status,
        "knowledge": {
            "loaded": loader.loaded,
            "invalid_entries": len(loader.invalid_entries),
            "counts": loader.counts(),
        },
        "llm": {"configured": settings.llm_configured, "provider": provider},
        "version": settings.app_version,
    }
