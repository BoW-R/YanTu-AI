"""管理员身份服务：首次引导创建、登录校验与响应序列化。

安全约束：
- 管理员表 `admin_users` 与学生 `users` 完全分离；
- 密码仅以 PBKDF2 哈希入库，环境变量 `ADMIN_PASSWORD` 只在首次引导时读取，不写库、不写日志、不返回接口；
- 无管理员且未配置密码时，控制台登录返回 503 `admin_not_configured` 并提示配置项。
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.security import create_admin_access_token, hash_password, verify_dummy_password, verify_password
from app.db.models import AdminUser, utcnow

logger = logging.getLogger("yantu.admin")


def any_admin_exists(db: Session) -> bool:
    """判断是否已存在任意管理员账号（供登录接口区分 503 未配置与 401 凭证错误）。"""

    return bool(db.scalar(select(func.count()).select_from(AdminUser)))


def bootstrap_admin(db: Session) -> bool:
    """首次启动引导：仅当管理员表为空、`ADMIN_PASSWORD` 非空且长度 >= 12 时创建管理员。

    返回是否新建了管理员；密码为空或过短时仅记录不含密码的警告，不创建、不阻断启动。
    """

    if any_admin_exists(db):
        return False
    settings = get_settings()
    username = (settings.admin_username or "admin").strip() or "admin"
    password = settings.admin_password or ""
    if not password.strip():
        logger.warning("未配置 ADMIN_PASSWORD，运营控制台暂无管理员可登录；请在环境变量设置强密码后重启")
        return False
    if len(password) < 12:
        logger.warning("ADMIN_PASSWORD 长度不足 12 位，未创建初始管理员；请设置至少 12 位强密码后重启")
        return False
    admin = AdminUser(username=username, password_hash=hash_password(password), role="admin", is_active=True)
    db.add(admin)
    db.commit()
    logger.info("已根据环境变量创建初始管理员账号 `%s`（密码仅存哈希）", username)
    return True


def authenticate_admin(db: Session, username: str, password: str) -> AdminUser | None:
    """校验管理员用户名与密码：成功返回 AdminUser 并更新 `last_login_at`，失败返回 None。"""

    admin = db.scalar(select(AdminUser).where(AdminUser.username == username.strip()))
    if admin is None or not admin.is_active:
        verify_dummy_password(password)
        return None
    if not verify_password(password, admin.password_hash):
        return None
    admin.last_login_at = utcnow()
    return admin


def issue_admin_token(admin: AdminUser) -> str:
    """为管理员签发带 `scope=admin` 的 JWT（有效期取 ADMIN_TOKEN_EXPIRE_HOURS）。"""

    return create_admin_access_token(admin.id, admin.username, admin.role)


def serialize_admin(admin: AdminUser) -> dict[str, Any]:
    """管理员响应序列化：只返回 id/username/role/状态与时间字段，不包含密码哈希。"""

    return {
        "id": admin.id,
        "username": admin.username,
        "role": admin.role,
        "is_active": admin.is_active,
        "created_at": admin.created_at.isoformat() if admin.created_at else None,
        "last_login_at": admin.last_login_at.isoformat() if admin.last_login_at else None,
    }
