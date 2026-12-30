"""请求依赖：数据库会话、当前登录用户、鉴权。"""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import decode_access_token
from app.db.models import AdminUser, StudentProfile, User
from app.db.session import get_db
from app.services import student_profile_service

DbSession = Annotated[Session, Depends(get_db)]


def get_current_user(
    db: DbSession,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> User:
    """鉴权依赖：解析 `Authorization: Bearer <jwt>` 并返回当前用户。


    缺少/格式错误 token 或用户不存在时统一抛出 401 `unauthorized`；
    `CurrentUser` 依赖被所有用户态路由使用，据此实现按 `user.id` 的数据隔离。
    """

    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(401, "unauthorized", "请先登录后再访问")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise AppError(401, "unauthorized", "请先登录后再访问")
    payload = decode_access_token(token)
    # 管理员 token 即使 sub 与某个学生 ID 相同也绝不用于学生接口
    if payload.get("scope") == "admin" or payload.get("aud") == "admin":
        raise AppError(401, "unauthorized", "登录状态无效或已过期，请重新登录")
    aud = payload.get("aud")
    if aud is not None and aud != "student":
        raise AppError(401, "unauthorized", "登录状态无效或已过期，请重新登录")
    user = db.get(User, payload["sub"])
    if user is None:
        raise AppError(401, "unauthorized", "用户不存在或登录已失效")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_current_complete_user(user: CurrentUser, db: DbSession) -> User:
    """业务鉴权依赖：当前用户必须已补齐学号、学院、专业、姓名，否则返回 403。

    认证接口（/api/auth/me、change-password、complete-profile）仍使用 `CurrentUser`，
    保证未补齐老用户可登录、查看当前用户、修改密码并进入补齐流程；
    所有学生业务接口使用本依赖强制补齐后方可访问。
    """

    profile = db.get(StudentProfile, user.id)
    requires, missing, _values = student_profile_service.required_fields_status(profile)
    if requires:
        raise AppError(
            403,
            "profile_completion_required",
            "请先补齐学号、学院、专业、姓名后再继续使用",
            {"missing_fields": missing},
        )
    return user


ProfileRequiredUser = Annotated[User, Depends(get_current_complete_user)]


def get_current_admin(
    db: DbSession,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> AdminUser:
    """管理员鉴权依赖：解析 `Authorization: Bearer <jwt>` 并要求 token 带 `scope=admin`。

    - 缺少 / 格式错误 / 过期 token：401 `unauthorized`；
    - token 有效但不是管理员 scope（例如学生 token）或管理员不存在/已停用：403 `admin_required`；
    - 与 `get_current_user` 完全独立：学生 token 无 `scope=admin`，访问任何 `/api/admin/*` 都会被拒绝。
    """

    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(401, "unauthorized", "请先登录管理员账号")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise AppError(401, "unauthorized", "请先登录管理员账号")
    payload = decode_access_token(token)
    if payload.get("scope") != "admin":
        raise AppError(403, "admin_required", "需要管理员权限")
    aud = payload.get("aud")
    if aud is not None and aud != "admin":
        raise AppError(403, "admin_required", "需要管理员权限")
    admin = db.get(AdminUser, payload.get("sub"))
    if admin is None or not admin.is_active:
        raise AppError(403, "admin_required", "需要管理员权限或管理员账号已停用")
    return admin


CurrentAdmin = Annotated[AdminUser, Depends(get_current_admin)]
