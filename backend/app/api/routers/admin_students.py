"""运营控制台学生账号管理路由（需管理员 JWT）。

- `GET /api/admin/students`：学生安全字段分页列表（无密码哈希）；
- `POST /api/admin/students/{user_id}/reset-password`：生成或手动设定一次性新密码，
  新密码仅在当次响应返回且 `Cache-Control: no-store`。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin, DbSession
from app.services import audit_service, student_account_service, vote_hash_service
from app.core.errors import AppError

router = APIRouter(prefix="/admin/students", tags=["admin-students"])


class ResetPasswordInput(BaseModel):
    """重置学生密码请求：mode=generate 自动生成，mode=manual 需提供 8-128 位新密码。"""

    mode: Literal["generate", "manual"] = "generate"
    new_password: str | None = Field(default=None, max_length=256)


class AdminVoteHashInput(BaseModel):
    """管理员设置/替换学生保研定位站点 Hash 请求体。"""

    model_config = {"extra": "forbid"}

    hash: str = Field(min_length=1, max_length=128)


@router.get("")
def admin_list_students(
    _admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None, max_length=64),
):
    """学生账号分页列表：仅返回安全字段，绝不包含 `password_hash`。"""

    return student_account_service.list_students(db, page=page, page_size=page_size, q=q)


@router.post("/{user_id}/reset-password")
def admin_reset_student_password(
    user_id: str,
    payload: ResetPasswordInput,
    admin: CurrentAdmin,
    db: DbSession,
    response: Response,
):
    """重置学生密码：新密码仅本次返回，数据库只存不可逆哈希，审计不含明文。"""

    result = student_account_service.reset_student_password(
        db,
        user_id=user_id,
        mode=payload.mode,
        new_password=payload.new_password,
        admin=admin,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return result


@router.get("/{user_id}/vote-hash")
def admin_get_student_vote_hash(user_id: str, admin: CurrentAdmin, db: DbSession, response: Response):
    """管理员查看学生绑定的保研定位站点 Hash：仅管理员可见，响应 no-store，审计不含 Hash 值。"""

    from app.db.models import User

    user = db.get(User, user_id)
    if user is None:
        raise AppError(404, "user_not_found", "学生账号不存在")
    info = vote_hash_service.hash_status(db, user.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_VOTE_HASH_VIEW,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="user",
        target_id=user.id,
        detail={"viewed": True},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "user_id": user.id,
        "saved": info["saved_hash_status"] == "saved",
        "hash": info["saved_hash"],
        "source": info["saved_hash_source"],
        "source_label": info["saved_hash_source_label"],
        "saved_at": info["saved_hash_saved_at"],
        "notice": info["saved_hash_notice"],
    }


@router.put("/{user_id}/vote-hash")
def admin_set_student_vote_hash(
    user_id: str,
    payload: AdminVoteHashInput,
    admin: CurrentAdmin,
    db: DbSession,
    response: Response,
):
    """管理员设置/替换学生站点 Hash：格式校验、加密存储、响应不回显 Hash。"""

    if not vote_hash_service.is_valid_hash(payload.hash):
        raise AppError(422, "invalid_hash", "Hash 格式不合法")
    try:
        row = vote_hash_service.save_hash(
            db,
            user_id,
            payload.hash,
            source="admin_set",
            site_base_url=vote_hash_service.current_site_base_url(),
            admin=admin,
        )
    except AppError:
        db.rollback()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_VOTE_HASH_SET,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="user",
        target_id=user_id,
        detail={"source": "admin_set"},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "ok": True,
        "user_id": user_id,
        "saved_hash_status": "saved",
        "saved_at": row.saved_at.isoformat() if row.saved_at else None,
    }


@router.delete("/{user_id}/vote-hash")
def admin_clear_student_vote_hash(user_id: str, admin: CurrentAdmin, db: DbSession, response: Response):
    """管理员清除学生绑定的站点 Hash。"""

    from app.db.models import User

    user = db.get(User, user_id)
    if user is None:
        raise AppError(404, "user_not_found", "学生账号不存在")
    vote_hash_service.clear_hash(db, user.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_VOTE_HASH_CLEAR,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="user",
        target_id=user.id,
        detail={"source": "admin_clear"},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"ok": True, "user_id": user.id, "saved_hash_status": "none"}
