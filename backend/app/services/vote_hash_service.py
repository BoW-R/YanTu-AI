"""学生账号绑定保研定位站点 Hash 服务（仅 Fernet 密文落库，不回显到日志/审计）。"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import StudentVoteHash, User, utcnow
from app.services.runtime_config_service import (
    _decrypt_secret,
    _encrypt_secret,
    _fernet_info,
    get_effective_settings,
)

logger = logging.getLogger("yantu.vote_hash")

HASH_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{1,128}$")
SOURCE_LABELS: dict[str, str] = {
    "register": "一键注册",
    "owner_set": "本人绑定",
    "admin_set": "管理员设置",
    "login_bind": "登录绑定",
}


def is_valid_hash(value: Any) -> bool:
    """校验 Hash 是否满足上游允许字符集与长度。"""

    return isinstance(value, str) and bool(HASH_RE.fullmatch(value.strip()))


def _ensure_encryption_available() -> None:
    fernet, _mode = _fernet_info()
    if fernet is None:
        raise AppError(503, "vote_hash_save_failed", "服务端加密能力不可用，Hash 未保存")


def save_hash(
    db: Session,
    user_id: str,
    hash_value: str,
    *,
    source: str = "register",
    site_base_url: str = "",
    admin: Any | None = None,
) -> StudentVoteHash:
    """加密保存/覆盖学生账号綁定的站点 Hash；不记录 Hash 值到日志与审计。"""

    if not is_valid_hash(hash_value):
        raise AppError(422, "invalid_hash", "Hash 格式不合法")
    if source not in SOURCE_LABELS:
        raise AppError(422, "validation_error", "Hash 来源不合法")
    user = db.get(User, user_id)
    if user is None:
        raise AppError(404, "user_not_found", "学生账号不存在")
    _ensure_encryption_available()
    ciphertext = _encrypt_secret(hash_value.strip())
    now = utcnow()
    row = db.get(StudentVoteHash, user_id)
    admin_id = getattr(admin, "id", None) if admin is not None else None
    admin_username = getattr(admin, "username", None) if admin is not None else None
    if row is None:
        row = StudentVoteHash(
            user_id=user_id,
            site_base_url=site_base_url or "",
            hash_ciphertext=ciphertext,
            hash_source=source,
            saved_at=now,
            updated_by_admin_id=admin_id,
            updated_by_username=admin_username,
        )
        db.add(row)
    else:
        row.site_base_url = site_base_url or row.site_base_url or ""
        row.hash_ciphertext = ciphertext
        row.hash_source = source
        row.saved_at = now
        row.updated_at = now
        row.updated_by_admin_id = admin_id
        row.updated_by_username = admin_username
    db.flush()
    return row


def get_hash_record(db: Session, user_id: str) -> StudentVoteHash | None:
    """读取学生绑定记录（不解密）。"""

    return db.get(StudentVoteHash, user_id)


def get_hash(db: Session | None, user_id: str) -> str | None:
    """解密返回学生绑定的 Hash；记录不存在或解密失败返回 None（不记录密文/明文）。"""

    if db is None:
        return None
    row = db.get(StudentVoteHash, user_id)
    if row is None:
        return None
    value = _decrypt_secret(row.hash_ciphertext, f"student_vote_hash:{user_id}")
    if value is None:
        return None
    return value


def masked_hash_from_record(row: StudentVoteHash | None) -> str | None:
    """从已加载的绑定记录直接解密并生成展示掩码（避免列表循环内 N+1 查询）。"""

    if row is None:
        return None
    value = _decrypt_secret(row.hash_ciphertext, f"student_vote_hash:{row.user_id}")
    if not value:
        return None
    if len(value) <= 4:
        return "****"
    return f"{value[:2]}****{value[-2:]}"


def get_masked_hash(db: Session | None, user_id: str) -> str | None:
    """返回仅用于控制台展示的掩码（首尾少量字符），无法解密时返回 None。"""

    if db is None:
        return None
    return masked_hash_from_record(db.get(StudentVoteHash, user_id))


def hash_status(db: Session | None, user_id: str) -> dict[str, Any]:
    """返回账号 Hash 状态与展示信息（仅本人/管理员接口使用）。"""

    if db is None:
        return {
            "saved_hash": None,
            "saved_hash_status": "none",
            "saved_hash_source": None,
            "saved_hash_source_label": None,
            "saved_hash_saved_at": None,
            "saved_hash_notice": None,
            "decryption_failed": False,
        }
    row = db.get(StudentVoteHash, user_id)
    if row is None:
        return {
            "saved_hash": None,
            "saved_hash_status": "none",
            "saved_hash_source": None,
            "saved_hash_source_label": None,
            "saved_hash_saved_at": None,
            "saved_hash_notice": None,
            "decryption_failed": False,
        }
    value = _decrypt_secret(row.hash_ciphertext, f"student_vote_hash:{user_id}")
    saved_at = row.saved_at.isoformat() if isinstance(row.saved_at, datetime) else None
    if value is None:
        return {
            "saved_hash": None,
            "saved_hash_status": "missing",
            "saved_hash_source": row.hash_source,
            "saved_hash_source_label": SOURCE_LABELS.get(row.hash_source, row.hash_source),
            "saved_hash_saved_at": saved_at,
            "saved_hash_notice": "已保存的 Hash 当前无法解密，请联系管理员重新设置",
            "decryption_failed": True,
        }
    return {
        "saved_hash": value,
        "saved_hash_status": "saved",
        "saved_hash_source": row.hash_source,
        "saved_hash_source_label": SOURCE_LABELS.get(row.hash_source, row.hash_source),
        "saved_hash_saved_at": saved_at,
        "saved_hash_notice": None,
        "decryption_failed": False,
    }


def clear_hash(db: Session, user_id: str) -> bool:
    """清除学生绑定的 Hash，返回是否存在绑定记录。"""

    row = db.get(StudentVoteHash, user_id)
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True


def current_site_base_url() -> str:
    settings = get_effective_settings()
    return (settings.vote_explore_base_url or "").strip().rstrip("/")
