"""定位合并页元数据路由：`GET /api/positioning-hub/meta`（需学生登录，只读配置，不外呼）。"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ProfileRequiredUser
from app.services import positioning_hub_service

router = APIRouter(prefix="/positioning-hub", tags=["positioning-hub"])


@router.get("/meta")
def positioning_hub_meta(_user: ProfileRequiredUser):
    """返回合并页 profile/explore 地址、视图列表与中文提示；不返回任何凭证。"""

    return positioning_hub_service.build_hub_meta()
