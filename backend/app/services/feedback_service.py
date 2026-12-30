"""学生反馈服务：提交内容校验、状态语义、查询隔离与管理员处理更新。

状态枚举 `pending`/`in_progress`/`resolved`/`closed`；仅 `resolved` 视为已解决。
接口响应统一返回 `status`、`status_label` 与 `is_resolved`，避免前后端口径不一致。
"""
from __future__ import annotations

import base64
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import AdminUser, FeedbackRecord, StudentProfile, User, utcnow

FEEDBACK_STATUSES = ("pending", "in_progress", "resolved", "closed")
FEEDBACK_STATUS_LABELS: dict[str, str] = {
    "pending": "待处理",
    "in_progress": "处理中",
    "resolved": "已解决",
    "closed": "已关闭（未解决）",
}
MAX_CONTENT_LENGTH = 2000
MAX_ADMIN_NOTE_LENGTH = 2000
MAX_FEEDBACK_IMAGES = 3
MAX_FEEDBACK_IMAGE_BYTES = 5 * 1024 * 1024
MAX_FEEDBACK_IMAGE_TOTAL_BYTES = 12 * 1024 * 1024
ALLOWED_FEEDBACK_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
logger = logging.getLogger("yantu.feedback")


def _uploads_root() -> Path:
    """反馈图片持久化目录：与 SQLite 数据库同目录的 uploads/feedback。"""

    from app.core.config import get_settings

    database_url = get_settings().database_url or ""
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        part = database_url.split("sqlite:///", 1)[-1]
        if part:
            return Path(part).expanduser().resolve().parent / "uploads" / "feedback"
    return Path("./data/uploads/feedback")


def _detect_image_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    if data[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif", "gif"
    return None


def save_feedback_image(user_id: str, data: bytes, *, original_name: str | None = None) -> dict[str, Any]:
    """校验并保存单张反馈图片，返回不含文件系统路径的元数据。"""

    if not data:
        raise AppError(422, "empty_file", "请选择非空的图片文件")
    if len(data) > MAX_FEEDBACK_IMAGE_BYTES:
        raise AppError(413, "file_too_large", "单张图片不能超过 5MB")
    detected = _detect_image_type(data)
    if detected is None:
        raise AppError(422, "unsupported_image_type", "仅支持 PNG、JPEG、WebP、GIF 图片")
    mime, extension = detected
    feedback_id = secrets.token_hex(12)
    subdir = _uploads_root() / user_id
    filename = f"{feedback_id}.{extension}"
    temp_path = subdir / f".{filename}.tmp"
    target_path = subdir / filename
    try:
        subdir.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(data)
        os.replace(temp_path, target_path)
    except OSError as exc:
        for path in (temp_path, target_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise AppError(500, "feedback_image_save_failed", "反馈图片保存失败，请稍后重试") from exc
    return {
        "id": feedback_id,
        "filename": filename,
        "original_name": (original_name or "image")[:120],
        "mime": mime,
        "size": len(data),
    }


def load_feedback_image(meta: dict[str, Any]) -> tuple[bytes, str] | None:
    """按元数据读取反馈图片，拒绝路径穿越；文件不存在返回 None。"""

    filename = str((meta or {}).get("filename") or "")
    if not filename or Path(filename).name != filename or "/" in filename or "\\" in filename:
        return None
    # filename 为服务端生成；从记录中的 user_id 拼路径
    user_id = str((meta or {}).get("user_id") or "")
    if not user_id or Path(user_id).name != user_id or "/" in user_id or "\\" in user_id:
        return None
    path = _uploads_root() / user_id / filename
    try:
        data = path.read_bytes()
    except OSError:
        return None
    mime = str((meta or {}).get("mime") or "application/octet-stream")
    return data, mime


def serialize_feedback_image(meta: dict[str, Any], *, include_data: bool = True) -> dict[str, Any]:
    """反馈图片元数据；include_data=True 时返回受鉴权接口 data URL（不暴露服务器路径）。"""

    item = {
        "id": meta.get("id"),
        "original_name": meta.get("original_name"),
        "mime": meta.get("mime"),
        "size": meta.get("size"),
    }
    if include_data:
        loaded = load_feedback_image(meta)
        if loaded is not None:
            data, mime = loaded
            item["data_url"] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    return item


def _iso(value: datetime | None) -> str | None:
    """将时间统一序列化为带 UTC 时区的 ISO 8601 字符串；空值返回 None。"""

    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def validate_status(value: str) -> str:
    """校验反馈状态枚举，非法值返回 422 `validation_error`。"""

    if value not in FEEDBACK_STATUSES:
        raise AppError(422, "validation_error", "无效的反馈状态")
    return value


def normalize_content(raw: str) -> str:
    """归一化学生反馈正文：去首尾空白、限制 1–2000 字并拒绝控制字符（保留换行与制表符）。"""

    content = (raw or "").strip()
    if not content:
        raise AppError(422, "validation_error", "请填写反馈内容")
    if len(content) > MAX_CONTENT_LENGTH:
        raise AppError(422, "validation_error", "反馈内容不能超过 2000 字")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127 for ch in content):
        raise AppError(422, "validation_error", "反馈内容包含非法控制字符")
    return content


def normalize_admin_note(raw: str | None) -> str | None:
    """归一化管理员处理备注：去首尾空白，空字符串归一为 None，最长 2000 字。"""

    if raw is None:
        return None
    note = raw.strip()
    if not note:
        return None
    if len(note) > MAX_ADMIN_NOTE_LENGTH:
        raise AppError(422, "validation_error", "管理员处理备注不能超过 2000 字")
    return note


def serialize_feedback(record: FeedbackRecord) -> dict[str, Any]:
    """学生端反馈项序列化：不包含管理员 ID/用户名或内部处理痕迹。"""

    status = record.status
    return {
        "id": record.id,
        "content": record.content,
        "status": status,
        "status_label": FEEDBACK_STATUS_LABELS.get(status, status),
        "is_resolved": status == "resolved",
        "admin_note": record.admin_note,
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
        "handled_at": _iso(record.handled_at),
        "resolved_at": _iso(record.resolved_at),
        "images": [
            serialize_feedback_image({**(meta or {}), "user_id": record.user_id})
            for meta in (record.images or [])
            if isinstance(meta, dict)
        ],
    }


def serialize_admin_feedback(
    record: FeedbackRecord,
    user: User | None,
    profile: StudentProfile | None,
    handled_by_username: str | None = None,
) -> dict[str, Any]:
    """管理端反馈项序列化：补充提交学生安全字段与处理管理员用户名，不含密码哈希等敏感字段。"""

    item = serialize_feedback(record)
    item.update(
        {
            "user_id": record.user_id,
            "username": user.username if user else None,
            "student_no": profile.student_no if profile else None,
            "full_name": profile.full_name if profile else None,
            "handled_by_username": handled_by_username,
        }
    )
    return item


def create_feedback(db: Session, user: User, content: str, images: list[dict[str, Any]] | None = None) -> FeedbackRecord:
    """创建一条默认状态为 pending 的学生反馈并加入当前事务（调用方负责 commit）。"""

    normalized = normalize_content(content)
    now = utcnow()
    stored_images: list[dict[str, Any]] = []
    for meta in images or []:
        if not isinstance(meta, dict) or not meta.get("filename"):
            continue
        stored_images.append({
            "id": meta.get("id"),
            "filename": meta.get("filename"),
            "original_name": meta.get("original_name") or "image",
            "mime": meta.get("mime") or "application/octet-stream",
            "size": int(meta.get("size") or 0),
        })
        if len(stored_images) >= MAX_FEEDBACK_IMAGES:
            break
    record = FeedbackRecord(
        user_id=user.id,
        content=normalized,
        status="pending",
        images=stored_images,
        created_at=now,
        updated_at=now,
    )
    db.add(record)
    db.flush()
    return record


def list_my_feedback(db: Session, user: User) -> list[FeedbackRecord]:
    """返回当前登录学生的全部反馈（按提交时间倒序），始终按 user_id 隔离。"""

    return list(
        db.scalars(
            select(FeedbackRecord)
            .where(FeedbackRecord.user_id == user.id)
            .order_by(FeedbackRecord.created_at.desc(), FeedbackRecord.id.desc())
        ).all()
    )


def list_admin_feedback(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """管理端汇总反馈列表：支持状态筛选、关键词检索（内容/用户名/学号/姓名）与分页。"""

    conditions = []
    if status:
        validate_status(status)
        conditions.append(FeedbackRecord.status == status)
    keyword = (q or "").strip()
    if len(keyword) > 64:
        raise AppError(422, "validation_error", "搜索关键词不能超过 64 字")
    if keyword:
        pattern = f"%{keyword}%"
        conditions.append(
            or_(
                FeedbackRecord.content.ilike(pattern),
                User.username.ilike(pattern),
                StudentProfile.student_no.ilike(pattern),
                StudentProfile.full_name.ilike(pattern),
            )
        )

    count_stmt = (
        select(func.count())
        .select_from(FeedbackRecord)
        .join(User, FeedbackRecord.user_id == User.id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int(db.scalar(count_stmt) or 0)

    stmt = (
        select(FeedbackRecord, User, StudentProfile)
        .join(User, FeedbackRecord.user_id == User.id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = (
        stmt.order_by(FeedbackRecord.created_at.desc(), FeedbackRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = db.execute(stmt).all()

    admin_ids = {row[0].handled_by_admin_id for row in rows if row[0].handled_by_admin_id}
    admin_names: dict[str, str] = {}
    if admin_ids:
        admin_names = {
            admin_id: username
            for admin_id, username in db.execute(
                select(AdminUser.id, AdminUser.username).where(AdminUser.id.in_(admin_ids))
            ).all()
        }
    items = [
        serialize_admin_feedback(
            record,
            user,
            profile,
            admin_names.get(record.handled_by_admin_id) if record.handled_by_admin_id else None,
        )
        for record, user, profile in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def update_feedback(
    db: Session,
    admin: AdminUser,
    feedback_id: str,
    *,
    status_provided: bool,
    status: str | None,
    note_provided: bool,
    admin_note: str | None,
) -> tuple[FeedbackRecord, bool, str, bool]:
    """管理员更新反馈状态/备注。

    返回 `(record, changed, old_status, note_changed)`；状态未变化且备注无变化时不更新字段与时间。
    """

    record = db.get(FeedbackRecord, feedback_id)
    if record is None:
        raise AppError(404, "feedback_not_found", "反馈不存在")
    if not status_provided and not note_provided:
        raise AppError(422, "validation_error", "请至少提交处理状态或管理员备注")

    old_status = record.status
    old_note = record.admin_note
    new_status = validate_status(status) if status_provided and status is not None else old_status
    new_note = normalize_admin_note(admin_note) if note_provided else old_note

    note_changed = note_provided and new_note != old_note
    status_changed = new_status != old_status
    if not status_changed and not note_changed:
        return record, False, old_status, False

    now = utcnow()
    if status_changed:
        record.status = new_status
        if new_status == "resolved" and old_status != "resolved":
            record.resolved_at = now
        elif old_status == "resolved" and new_status != "resolved":
            record.resolved_at = None
    if note_changed:
        record.admin_note = new_note
    record.handled_at = now
    record.handled_by_admin_id = admin.id
    record.updated_at = now
    db.flush()
    return record, True, old_status, note_changed


def load_feedback_admin_item(db: Session, record: FeedbackRecord) -> dict[str, Any]:
    """按反馈记录组装管理端单项响应（补充学生信息与管理员用户名）。"""

    user = db.get(User, record.user_id)
    profile = db.get(StudentProfile, record.user_id)
    handled_by_username = None
    if record.handled_by_admin_id:
        handler = db.get(AdminUser, record.handled_by_admin_id)
        handled_by_username = handler.username if handler else None
    return serialize_admin_feedback(record, user, profile, handled_by_username)
