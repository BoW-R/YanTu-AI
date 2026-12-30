"""学生账号管理服务：管理员查看学生安全字段与一次性密码重置。

安全约定：列表绝不返回 `password_hash`；重置后数据库只保存 PBKDF2 不可逆哈希；
新密码仅在当次响应返回，不写入审计日志、日志或错误消息。
"""
from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import hash_password
from app.db.models import User, utcnow
from app.services import audit_service, monitor_service

# 排除易混淆字符 0/O/1/l/I
_TEMP_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
_TEMP_PASSWORD_LENGTH = 16


def generate_temporary_password(length: int = _TEMP_PASSWORD_LENGTH) -> str:
    """使用 secrets 生成指定长度的临时密码（大小写字母与数字，排除易混淆字符）。"""

    size = max(8, min(128, int(length)))
    return "".join(secrets.choice(_TEMP_PASSWORD_ALPHABET) for _ in range(size))


def list_students(db: Session, *, page: int = 1, page_size: int = 20, q: str | None = None) -> dict[str, Any]:
    """分页列出学生账号安全字段（含学籍四字段，支持按用户名/学号/姓名检索），绝不返回密码哈希。"""

    result = monitor_service.list_users(db, page=page, page_size=page_size, q=q)
    items = result.get("items") or []
    if items:
        ids = [item["id"] for item in items]
        updated_map = {
            user_id: updated_at
            for user_id, updated_at in db.execute(
                select(User.id, User.updated_at).where(User.id.in_(ids))
            ).all()
        }
        for item in items:
            updated_at = updated_map.get(item["id"])
            if isinstance(updated_at, datetime) and updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=monitor_service.timezone.utc)
            item["updated_at"] = updated_at.isoformat() if updated_at else None
            # 防御式移除敏感字段（monitor_service 本身不返回）
            item.pop("password_hash", None)
    else:
        result["items"] = items
    return result


def serialize_student(user: User, *, has_profile: bool = False, conversation_count: int = 0,
                      message_count: int = 0, service_run_count: int = 0, last_active_at: str | None = None) -> dict[str, Any]:
    """单用户安全字段序列化（无密码哈希）。"""

    return {
        "id": user.id,
        "username": user.username,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
        "has_profile": has_profile,
        "conversation_count": conversation_count,
        "message_count": message_count,
        "service_run_count": service_run_count,
        "last_active_at": last_active_at,
    }


def reset_student_password(
    db: Session,
    *,
    user_id: str,
    mode: str,
    new_password: str | None,
    admin: Any,
) -> dict[str, Any]:
    """管理员重置学生密码：生成或手动设定；返回仅本次可见的新密码并写脱敏审计。"""

    user = db.get(User, user_id)
    if user is None:
        raise AppError(404, "user_not_found", "学生账号不存在")
    if mode not in {"generate", "manual"}:
        raise AppError(422, "validation_error", "mode 仅允许 generate 或 manual")
    if mode == "generate":
        password = generate_temporary_password()
    else:
        raw = new_password if isinstance(new_password, str) else ""
        if len(raw) < 8 or len(raw) > 128:
            raise AppError(422, "validation_error", "手动设定的新密码长度需为 8-128 位")
        password = raw

    user.password_hash = hash_password(password)
    user.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_RESET_PASSWORD,
        actor_type="admin",
        actor_id=getattr(admin, "id", None),
        actor_username=getattr(admin, "username", None),
        target_type="user",
        target_id=user.id,
        detail={"username": user.username, "mode": mode},
    )
    db.commit()
    return {
        "ok": True,
        "user_id": user.id,
        "username": user.username,
        "temporary_password": password,
        "notice": "新密码仅在本次响应中显示，请立即通过安全渠道转交；系统只保存不可逆哈希，关闭后无法再次查看。",
    }
