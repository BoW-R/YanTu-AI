"""关于页内容服务：打赏说明文案与两类二维码图片的持久化、校验、替换与读取。

存储约定：图片保存在 SQLite 数据库文件同目录下的 `uploads/about/`（随部署数据卷持久化），
数据库只保存服务端生成的版本化文件名与 MIME/大小/更新时间；接口以受鉴权 JSON 的 `data:` URL 返回，
不暴露文件系统路径，也不开放静态目录。
"""
from __future__ import annotations

import base64
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import AboutContent, AdminUser, utcnow
from app.services import audit_service

logger = logging.getLogger("yantu")

DEFAULT_DONATION_TEXT = (
    "如果觉得好用欢迎打赏，打赏的金额将大部分用于补充大模型 token、服务器的运维、抓取信息的付费网页等支出。"
)
MAX_DONATION_TEXT_LENGTH = 2000
MAX_ABOUT_IMAGE_BYTES = 5 * 1024 * 1024
ASSET_SLOTS = ("payment_qr", "community_qr")
_SLOT_LABELS = {"payment_qr": "收款码", "community_qr": "社群群聊二维码"}


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def get_about_assets_dir() -> Path:
    """解析关于页图片持久化目录：SQLite 数据库父目录下的 `uploads/about`。

    数据库为非 SQLite / 内存库时兜底为相对路径 `./data/uploads/about`；目录仅在写入时创建。
    """

    database_url = get_settings().database_url or ""
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        path_part = database_url.split("sqlite:///", 1)[-1]
        if path_part:
            return Path(path_part).expanduser().resolve().parent / "uploads" / "about"
    return Path("./data/uploads/about")


def validate_slot(slot: str) -> str:
    """校验图片槽位白名单，非法槽位返回 422 `invalid_asset_slot`。"""

    if slot not in ASSET_SLOTS:
        raise AppError(422, "invalid_asset_slot", "图片类型无效，仅支持收款码或社群群聊二维码")
    return slot


def detect_image_type(data: bytes) -> tuple[str, str]:
    """按文件魔数识别图片类型，仅允许 PNG/JPEG/WebP；返回 `(mime, extension)`。"""

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise AppError(422, "unsupported_image_type", "仅支持 PNG、JPEG、WebP 图片")


def normalize_donation_text(raw: str) -> str:
    """归一化打赏说明文案：去首尾空白并限制 1–2000 字。"""

    text = (raw or "").strip()
    if not text:
        raise AppError(422, "validation_error", "请填写打赏说明文案")
    if len(text) > MAX_DONATION_TEXT_LENGTH:
        raise AppError(422, "validation_error", "打赏说明文案不能超过 2000 字")
    return text


def _get_or_create_record(db: Session) -> AboutContent:
    """懒创建单行关于页记录；调用方负责 commit。"""

    record = db.get(AboutContent, "default")
    if record is None:
        now = utcnow()
        record = AboutContent(
            id="default",
            donation_text=DEFAULT_DONATION_TEXT,
            created_at=now,
            updated_at=now,
        )
        db.add(record)
        db.flush()
    return record


def _safe_asset_path(filename: str) -> Path | None:
    """将数据库中的服务端文件名解析为持久化目录内的路径，拒绝任何路径分隔符。"""

    if not filename or Path(filename).name != filename or "/" in filename or "\\" in filename:
        return None
    return get_about_assets_dir() / filename


def _unlink_quietly(filename: str | None) -> None:
    """提交成功后清理旧版本文件；失败仅忽略，不影响已提交的元数据。"""

    if not filename:
        return
    path = _safe_asset_path(filename)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:  # pragma: no cover - 磁盘异常兜底
        logger.warning("关于页旧版本图片清理失败，已忽略")


def _empty_asset() -> dict[str, Any]:
    return {"present": False, "mime": None, "size": None, "updated_at": None, "data_url": None}


def _serialize_asset(record: AboutContent | None, slot: str) -> dict[str, Any]:
    """读取持久化图片并编码为 data URL；文件缺失/不可读时按无图返回，不抛 500。"""

    if record is None:
        return _empty_asset()
    filename = getattr(record, f"{slot}_filename", None)
    mime = getattr(record, f"{slot}_mime", None)
    if not filename or not mime:
        return _empty_asset()
    path = _safe_asset_path(filename)
    if path is None:
        logger.warning("关于页%s图片元数据文件名非法，已按无图处理", _SLOT_LABELS.get(slot, slot))
        return _empty_asset()
    try:
        data = path.read_bytes()
    except OSError:
        logger.warning("关于页%s图片文件缺失或不可读，已按无图处理", _SLOT_LABELS.get(slot, slot))
        return _empty_asset()
    if not data:
        logger.warning("关于页%s图片文件为空，已按无图处理", _SLOT_LABELS.get(slot, slot))
        return _empty_asset()
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "present": True,
        "mime": mime,
        "size": len(data),
        "updated_at": _iso(getattr(record, f"{slot}_updated_at", None)),
        "data_url": f"data:{mime};base64,{encoded}",
    }


def serialize_about(db: Session, *, include_admin: bool = False) -> dict[str, Any]:
    """组装关于页响应；学生端不包含维护管理员用户名。"""

    record = db.get(AboutContent, "default")
    payload: dict[str, Any] = {
        "donation_text": record.donation_text if record else DEFAULT_DONATION_TEXT,
        "payment_qr": _serialize_asset(record, "payment_qr"),
        "community_qr": _serialize_asset(record, "community_qr"),
        "updated_at": _iso(record.updated_at) if record else None,
    }
    if include_admin:
        payload["updated_by_username"] = record.updated_by_admin_username if record else None
    return payload


def update_donation_text(db: Session, admin: AdminUser, raw_text: str) -> AboutContent:
    """更新打赏说明文案并写审计（调用方提交事务前先 flush）。"""

    text = normalize_donation_text(raw_text)
    record = _get_or_create_record(db)
    changed = record.donation_text != text
    now = utcnow()
    record.donation_text = text
    record.updated_by_admin_id = admin.id
    record.updated_by_admin_username = admin.username
    record.updated_at = now
    audit_service.write_audit(
        db,
        audit_service.ACTION_ABOUT_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="about_content",
        target_id="default",
        detail={"donation_text_changed": changed, "text_length": len(text)},
    )
    db.flush()
    return record


def save_asset(db: Session, admin: AdminUser, slot: str, data: bytes) -> tuple[AboutContent, str | None]:
    """校验并保存/替换指定槽位图片，原子写入持久化目录并更新元数据与审计（调用方负责提交）。

    返回 `(record, old_filename)`；调用方在 commit 成功后清理 old_filename 指向的旧版本文件。
    """

    validate_slot(slot)
    if not data:
        raise AppError(422, "empty_file", "请选择非空的图片文件")
    if len(data) > MAX_ABOUT_IMAGE_BYTES:
        raise AppError(413, "file_too_large", "图片文件不能超过 5MB")
    mime, extension = detect_image_type(data)

    assets_dir = get_about_assets_dir()
    filename = f"{slot}_{secrets.token_hex(4)}.{extension}"
    temp_filename = f".{filename}.tmp-{secrets.token_hex(4)}"
    temp_path = assets_dir / temp_filename
    target_path = assets_dir / filename
    try:
        assets_dir.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(data)
        os.replace(temp_path, target_path)
    except OSError as exc:
        for path in (temp_path, target_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - 清理兜底
                pass
        raise AppError(500, "about_asset_save_failed", "图片保存失败，请稍后重试") from exc

    try:
        record = _get_or_create_record(db)
        old_filename = getattr(record, f"{slot}_filename", None)
        now = utcnow()
        setattr(record, f"{slot}_filename", filename)
        setattr(record, f"{slot}_mime", mime)
        setattr(record, f"{slot}_size", len(data))
        setattr(record, f"{slot}_updated_at", now)
        record.updated_by_admin_id = admin.id
        record.updated_by_admin_username = admin.username
        record.updated_at = now
        audit_service.write_audit(
            db,
            audit_service.ACTION_ABOUT_ASSET_UPLOAD,
            actor_type="admin",
            actor_id=admin.id,
            actor_username=admin.username,
            target_type="about_content",
            target_id="default",
            detail={"slot": slot, "mime": mime, "size": len(data), "filename": filename},
        )
        db.flush()
    except Exception:
        try:
            target_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - 清理兜底
            pass
        raise
    old_to_cleanup = old_filename if old_filename and old_filename != filename else None
    return record, old_to_cleanup


def cleanup_replaced_asset(filename: str | None) -> None:
    """在事务提交成功后清理被替换/删除的旧版本图片文件。"""

    _unlink_quietly(filename)


def delete_asset(db: Session, admin: AdminUser, slot: str) -> tuple[AboutContent, str | None]:
    """清空指定槽位图片元数据并写审计；返回 `(record, old_filename)` 供提交后清理旧文件。"""

    validate_slot(slot)
    record = db.get(AboutContent, "default")
    old_filename = getattr(record, f"{slot}_filename", None) if record else None
    if record is None or not old_filename:
        raise AppError(404, "about_asset_not_found", "该图片尚未上传")
    now = utcnow()
    setattr(record, f"{slot}_filename", None)
    setattr(record, f"{slot}_mime", None)
    setattr(record, f"{slot}_size", None)
    setattr(record, f"{slot}_updated_at", None)
    record.updated_by_admin_id = admin.id
    record.updated_by_admin_username = admin.username
    record.updated_at = now
    audit_service.write_audit(
        db,
        audit_service.ACTION_ABOUT_ASSET_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="about_content",
        target_id="default",
        detail={"slot": slot},
    )
    db.flush()
    return record, old_filename
