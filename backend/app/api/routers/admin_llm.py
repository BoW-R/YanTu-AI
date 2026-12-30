"""运营控制台模型 API 用量路由：`GET /api/admin/llm/usage`（需管理员 JWT）。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import CurrentAdmin, DbSession
from app.services import llm_usage_service

router = APIRouter(prefix="/admin/llm", tags=["admin-llm"])


@router.get("/usage")
def admin_llm_usage(
    _admin: CurrentAdmin,
    db: DbSession,
    refresh: bool = Query(default=False),
):
    """模型 API 剩余用量：优先服务商余额，读不到回退平台本地累计用量并标注口径。"""

    return llm_usage_service.get_usage_summary(db, allow_network=True, refresh=refresh)
