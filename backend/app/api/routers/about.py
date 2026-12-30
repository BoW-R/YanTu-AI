"""关于页学生读取接口（`/api/about`，需登录且已补齐学籍的学生）。

返回打赏说明文案与收款码、社群群聊二维码（以 `data:` URL 下发）；无图或文件缺失时按无图占位返回。
响应设置 `Cache-Control: no-store`，避免更新后浏览器缓存旧图；不含文件系统路径与管理员信息。
"""
from __future__ import annotations

from fastapi import APIRouter, Response

from app.api.deps import DbSession, ProfileRequiredUser
from app.services import about_service

router = APIRouter(prefix="/about", tags=["about"])


@router.get("")
def get_about(response: Response, user: ProfileRequiredUser, db: DbSession):
    """读取关于页内容 `GET /api/about`（需登录学生）。"""

    _ = user
    response.headers["Cache-Control"] = "no-store"
    return about_service.serialize_about(db, include_admin=False)
