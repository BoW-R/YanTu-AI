"""学生档案路由。"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import DbSession, ProfileRequiredUser
from app.schemas import ProfileInput
from app.services import profile_service

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("")
def get_profile(user: ProfileRequiredUser, db: DbSession):
    """获取当前用户学生档案 `GET /api/profile`（需登录）。


    响应 `{profile, completeness, missing_fields}`；未建档时 `profile=null`、完整度 0。
    数据按 `user.id` 隔离，不会读取其他用户档案。
    """

    return profile_service.get_profile_payload(db, user.id)


@router.put("")
def put_profile(payload: ProfileInput, user: ProfileRequiredUser, db: DbSession):
    """更新当前用户学生档案 `PUT /api/profile`（需登录）。


    请求体 `ProfileInput`；通过 `model_dump(exclude_unset=True)` 实现字段级合并，显式传入 `null` 时清空对应字段。
    响应在档案字段外附带 `completeness`、`missing_fields` 与联动后的 `progress`；校验失败返回 422。
    """

    data = payload.model_dump(exclude_unset=True)
    return profile_service.update_profile(db, user.id, data)
