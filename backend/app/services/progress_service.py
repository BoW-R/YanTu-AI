"""我的保研进度：六项固定数据模型、操作清单、材料上传与自动联动（只升不降）。

六个固定 key：profile、policy、positioning、research、camp_prep、mentor_contact；
状态优先级 not_started < in_progress < pending_completion < completed。
自动联动（save/评估/分析/匹配等触发）仅在目标状态更高时更新，用户手动设置的状态不会被降级。
材料文件仅所属用户可下载/删除，保存在 SQLite 数据库同目录 uploads/progress/<user_id>/ 下，不开放静态目录。
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import ProgressItem, ProgressMaterial, utcnow

logger = logging.getLogger("yantu.progress")

PROGRESS_ORDER: list[tuple[str, str]] = [
    ("profile", "个人背景档案"),
    ("policy", "校内推免政策分析"),
    ("positioning", "目标院校定位"),
    ("research", "科研经历提升"),
    ("camp_prep", "夏令营材料准备"),
    ("mentor_contact", "导师联系"),
]
PROGRESS_KEYS = [key for key, _title in PROGRESS_ORDER]
PROGRESS_TITLES = dict(PROGRESS_ORDER)

STATUS_LABELS: dict[str, str] = {
    "not_started": "未开始",
    "in_progress": "进行中",
    "pending_completion": "待完善",
    "completed": "已完成",
}
STATUS_ORDER: dict[str, int] = {
    "not_started": 0,
    "in_progress": 1,
    "pending_completion": 2,
    "completed": 3,
}

MAX_PROGRESS_FILE_BYTES = 10 * 1024 * 1024
MAX_PROGRESS_USER_BYTES = 100 * 1024 * 1024
MAX_SLOT_MATERIALS = 5

DOCUMENT_SLOTS = {
    "resume", "personal_statement", "recommendation", "outreach_draft", "policy_note", "mentor_list",
}
PROOF_SLOTS = {
    "transcript", "rank_certificate", "english_certificate", "research_proof", "school_requirement",
}

SLOT_TYPES: dict[str, tuple[str, ...]] = {
    **{slot: ("pdf", "docx", "doc") for slot in DOCUMENT_SLOTS},
    **{slot: ("pdf", "png", "jpeg") for slot in PROOF_SLOTS},
}
SLOT_LABELS: dict[str, str] = {
    "resume": "个人简历",
    "transcript": "成绩单",
    "policy_note": "政策核对记录/截图",
    "personal_statement": "个人陈述",
    "school_requirement": "院校要求材料",
    "research_proof": "科研/项目证明或论文首页",
    "rank_certificate": "排名证明",
    "recommendation": "推荐信",
    "english_certificate": "英语成绩证明",
    "outreach_draft": "套磁邮件草稿/发送版",
    "mentor_list": "导师联系清单",
}

# 每项进度的阶段指引、可勾选清单模板与材料槽位
PROGRESS_TEMPLATES: dict[str, dict[str, Any]] = {
    "profile": {
        "guidance": "先把成绩、科研与目标方向整理成可复用档案，并上传个人简历；简历会作为智能对话、院校定位与套磁辅导的材料。",
        "checklist": [
            {"key": "grades", "label": "完善成绩、排名或 GPA"},
            {"key": "research", "label": "填写科研与项目经历"},
            {"key": "competitions", "label": "填写竞赛、英语成绩"},
            {"key": "targets", "label": "确定目标方向与目标院校"},
        ],
        "slots": ["resume"],
    },
    "policy": {
        "guidance": "逐条核对校级与学院推免细则，把不确定的加分、排名口径记录下来并保存核对凭证。",
        "checklist": [
            {"key": "school_policy", "label": "阅读校级推免细则"},
            {"key": "college_policy", "label": "核对所在学院实施细则"},
            {"key": "ranking_rules", "label": "核对排名、加分与综合成绩计算"},
            {"key": "questions", "label": "记录疑问与结论"},
        ],
        "slots": [],
    },
    "positioning": {
        "guidance": "生成一次院校定位后，整理冲刺、匹配、拓展清单，并核对目标院校当年申请条件与材料。",
        "checklist": [
            {"key": "run_positioning", "label": "生成一次院校定位"},
            {"key": "shortlist", "label": "整理冲刺/匹配/拓展清单"},
            {"key": "verify_conditions", "label": "核对目标院校当年条件"},
            {"key": "apply_list", "label": "记录拟申请院校"},
        ],
        "slots": [],
    },
    "research": {
        "guidance": "把科研与项目经历按“问题—方法—结果”梳理清楚，准备论文首页或证明，并同步更新到简历。",
        "checklist": [
            {"key": "review_exp", "label": "梳理科研/项目经历"},
            {"key": "outputs", "label": "整理论文与成果"},
            {"key": "proofs", "label": "准备作品或证明材料"},
            {"key": "resume_update", "label": "更新简历中的科研亮点"},
        ],
        "slots": [],
    },
    "camp_prep": {
        "guidance": "按目标院校清单准备夏令营材料，并在截止前逐项核对报名时间与格式要求。",
        "checklist": [
            {"key": "resume", "label": "准备个人简历"},
            {"key": "transcript", "label": "准备成绩单与排名证明"},
            {"key": "recommendation", "label": "准备推荐信与个人陈述"},
            {"key": "deadlines", "label": "核对报名时间与院校清单"},
        ],
        "slots": [],
    },
    "mentor_contact": {
        "guidance": "筛选目标导师并生成套磁邮件草稿，发送前逐封核对研究方向与个人经历，并记录回复进度。",
        "checklist": [
            {"key": "shortlist_mentors", "label": "筛选目标导师"},
            {"key": "draft_email", "label": "生成套磁邮件草稿"},
            {"key": "send_check", "label": "发送前核对并线下发送"},
            {"key": "follow_up", "label": "记录回复与跟进"},
        ],
        "slots": [],
    },
}


def _template_for(key: str) -> dict[str, Any]:
    return PROGRESS_TEMPLATES.get(key, {"guidance": "", "checklist": [], "slots": []})


def _material_slots_payload(key: str) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    for slot in _template_for(key)["slots"]:
        accepted = SLOT_TYPES.get(slot, ("pdf", "docx", "doc"))
        slots.append({
            "key": slot,
            "label": SLOT_LABELS.get(slot, slot),
            "accepted_extensions": list(accepted),
            "max_size_bytes": MAX_PROGRESS_FILE_BYTES,
        })
    return slots


def get_progress_materials_dir(user_id: str) -> Path:
    """解析进度材料目录：SQLite 数据库父目录下 uploads/progress/<user_id>。"""

    database_url = get_settings().database_url or ""
    base = Path("./data/uploads/progress")
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        path_part = database_url.split("sqlite:///", 1)[-1]
        if path_part:
            base = Path(path_part).expanduser().resolve().parent / "uploads" / "progress"
    safe_user = re.sub(r"[^A-Za-z0-9_-]", "_", str(user_id))[:64]
    return base / safe_user


def init_progress(db: Session, user_id: str) -> None:
    """为用户补齐六个固定进度项（已存在的保持原状），状态初始化为 not_started；注册/登录时调用。"""

    existing = {
        row.key for row in db.scalars(select(ProgressItem).where(ProgressItem.user_id == user_id)).all()
    }
    missing = [
        ProgressItem(user_id=user_id, key=key, status="not_started", summary="", checklist_state={})
        for key, _title in PROGRESS_ORDER
        if key not in existing
    ]
    if missing:
        db.add_all(missing)
        db.commit()


def _serialize_material(material: ProgressMaterial) -> dict[str, Any]:
    return {
        "id": material.id,
        "slot": material.slot,
        "original_filename": material.original_filename,
        "size_bytes": material.size_bytes,
        "mime_type": material.mime_type,
        "note": material.note or "",
        "created_at": material.created_at.isoformat() if material.created_at else None,
        "download_url": f"/api/progress/materials/{material.id}/download",
        "preview_url": f"/api/progress/materials/{material.id}/preview",
        "delete_allowed": True,
    }


def _materials_for_user(db: Session, user_id: str) -> list[ProgressMaterial]:
    return list(
        db.scalars(
            select(ProgressMaterial)
            .where(ProgressMaterial.user_id == user_id, ProgressMaterial.deleted_at.is_(None))
            .order_by(ProgressMaterial.created_at.desc())
        ).all()
    )


def _extract_docx_text(path: Path) -> str:
    """用标准库从 DOCX 的 word/document.xml 提取正文，避免引入额外文档解析依赖。"""

    try:
        with zipfile.ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist():
                return ""
            root = ET.fromstring(archive.read("word/document.xml"))
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return ""
    parts: list[str] = []
    for node in root.iter():
        local_name = node.tag.rsplit("}", 1)[-1]
        if local_name == "t" and node.text:
            parts.append(node.text)
        elif local_name == "tab":
            parts.append(" ")
        elif local_name == "p":
            parts.append("\n")
    text = "".join(parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _decode_pdf_literal(raw: bytes) -> str:
    """解码 PDF 文本对象中的简单字面字符串；无法识别的字符直接忽略。"""

    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    text = raw.decode("latin-1", errors="ignore")
    text = re.sub(r"\\([nrtbf()\\])", lambda match: {
        "n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f",
        "(": "(", ")": ")", "\\": "\\",
    }.get(match.group(1), match.group(1)), text)
    text = re.sub(r"\\([0-7]{1,3})", lambda match: chr(int(match.group(1), 8)), text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_pdf_text(path: Path) -> str:
    """尽力提取 PDF 可读文本：优先 pypdf，缺失时用标准库解析简单文本流。"""

    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        extracted = "\n".join((page.extract_text() or "") for page in reader.pages)
        extracted = re.sub(r"\s+", " ", extracted).strip()
        if extracted:
            return extracted
    except Exception:  # noqa: BLE001
        pass
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    chunks = re.findall(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL)
    parts: list[str] = []
    for chunk in chunks[:80]:
        candidates = [chunk]
        try:
            candidates.append(zlib.decompress(chunk))
        except zlib.error:
            pass
        for content in candidates:
            for match in re.finditer(rb"\((?:\\.|[^\\()])*\)", content):
                text = _decode_pdf_literal(match.group(0)[1:-1])
                if text and len(text) >= 1:
                    parts.append(text)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def extract_material_text(material: ProgressMaterial) -> str:
    """读取材料可公开给当前用户服务的文本内容；不修改原文件。"""

    try:
        path = material_file_path(material)
    except AppError:
        return ""
    if not path.is_file():
        return ""
    mime = (material.mime_type or "").lower()
    suffix = Path(material.original_filename or "").suffix.lower()
    if mime == "application/pdf" or suffix == ".pdf":
        return _extract_pdf_text(path)
    if mime in {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/zip"} or suffix == ".docx":
        return _extract_docx_text(path)
    if mime.startswith("text/"):
        try:
            return path.read_text(encoding="utf-8", errors="ignore")[:12000]
        except OSError:
            return ""
    return ""


def resume_context(db: Session, user_id: str, *, max_chars: int = 2400) -> dict[str, Any]:
    """返回当前用户最新个人简历的文件名与可提取文本，供对话/定位/套磁服务使用。"""

    material = db.scalars(
        select(ProgressMaterial)
        .where(
            ProgressMaterial.user_id == user_id,
            ProgressMaterial.slot == "resume",
            ProgressMaterial.deleted_at.is_(None),
        )
        .order_by(ProgressMaterial.created_at.desc())
        .limit(1)
    ).first()
    if material is None:
        return {"filename": None, "text": "", "uploaded_at": None}
    text = extract_material_text(material)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()[:max_chars]
    return {
        "filename": material.original_filename,
        "text": text,
        "uploaded_at": material.created_at.isoformat() if material.created_at else None,
    }


def attach_resume_to_profile(db: Session, user_id: str, profile: dict[str, Any] | None) -> dict[str, Any] | None:
    """将最新个人简历文本附加到服务使用的档案副本，不写回 StudentProfile。"""

    context = resume_context(db, user_id)
    if not context["filename"] and not context["text"]:
        return profile
    result = dict(profile or {})
    if context["filename"]:
        result["resume_filename"] = context["filename"]
    if context["text"]:
        result["resume_text"] = context["text"]
    return result


def serialize_item(item: ProgressItem, materials: list[ProgressMaterial] | None = None) -> dict[str, Any]:
    """将 ProgressItem 序列化为响应项，附带中文标题、状态标签、阶段指引、清单与材料元数据。"""

    template = _template_for(item.key)
    state = item.checklist_state if isinstance(item.checklist_state, dict) else {}
    checklist = [
        {"key": entry["key"], "label": entry["label"], "checked": bool(state.get(entry["key"], False))}
        for entry in template["checklist"]
    ]
    allowed_slots = set(template.get("slots") or [])
    key_materials = [
        _serialize_material(m)
        for m in (materials or [])
        if m.progress_key == item.key and m.slot in allowed_slots
    ]
    return {
        "key": item.key,
        "title": PROGRESS_TITLES.get(item.key, item.key),
        "status": item.status,
        "status_label": STATUS_LABELS.get(item.status, item.status),
        "summary": item.summary or "",
        "guidance": template["guidance"],
        "checklist": checklist,
        "checklist_state": {entry["key"]: entry["checked"] for entry in checklist},
        "material_slots": _material_slots_payload(item.key),
        "materials": key_materials,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def get_progress_payload(db: Session, user_id: str) -> dict[str, Any]:
    """读取当前用户六项进度（缺失项自动创建），返回 `{items, completed, total}`，顺序固定。"""

    rows = db.scalars(select(ProgressItem).where(ProgressItem.user_id == user_id)).all()
    by_key = {row.key: row for row in rows}
    created: list[ProgressItem] = []
    for key, _title in PROGRESS_ORDER:
        if key not in by_key:
            row = ProgressItem(user_id=user_id, key=key, status="not_started", summary="", checklist_state={})
            by_key[key] = row
            created.append(row)
    if created:
        db.add_all(created)
        db.commit()
    materials = _materials_for_user(db, user_id)
    items = [serialize_item(by_key[key], materials) for key, _title in PROGRESS_ORDER]
    completed = sum(1 for item in items if item["status"] == "completed")
    return {"items": items, "completed": completed, "total": len(PROGRESS_ORDER)}


def advance_progress(
    db: Session,
    user_id: str,
    key: str,
    target_status: str,
    summary: str | None = None,
    commit: bool = True,
) -> ProgressItem | None:
    """自动联动：仅当新状态高于现有状态时生效，不降级用户手动状态。"""
    if key not in PROGRESS_KEYS or target_status not in STATUS_ORDER:
        return None
    row = db.get(ProgressItem, (user_id, key))
    if row is None:
        row = ProgressItem(user_id=user_id, key=key, status="not_started", summary="", checklist_state={})
        db.add(row)
        db.flush()
    # 只升不降：只有新状态严格高于现有状态时才自动更新，避免覆盖用户手动进度
    if STATUS_ORDER[target_status] > STATUS_ORDER.get(row.status, 0):
        row.status = target_status
        if summary is not None:
            row.summary = summary
        if commit:
            db.commit()
        return row
    if summary is not None and not row.summary and commit:
        row.summary = summary
        db.commit()
    return row


def _validate_checklist_merge(key: str, checked: Any) -> dict[str, bool]:
    if key not in PROGRESS_KEYS:
        raise AppError(404, "progress_not_found", "未找到该保研进度项")
    if not isinstance(checked, dict):
        raise AppError(422, "validation_error", "checklist 需为对象")
    allowed = {entry["key"] for entry in _template_for(key)["checklist"]}
    result: dict[str, bool] = {}
    for item_key, value in checked.items():
        if item_key not in allowed:
            raise AppError(422, "invalid_checklist_item", "清单项不合法")
        if not isinstance(value, bool):
            raise AppError(422, "validation_error", "清单勾选值需为布尔值")
        result[item_key] = value
    return result


def update_progress(
    db: Session,
    user_id: str,
    key: str,
    status: str | None,
    summary: str | None,
    checklist_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """手动更新进度项：按 `(user_id, key)` 隔离；未知 key 返回 404，非法状态返回 422；

    手动设置的状态与说明优先于自动联动结果，保存后返回序列化项。
    """

    if key not in PROGRESS_KEYS:
        raise AppError(404, "progress_not_found", "未找到该保研进度项")
    row = db.get(ProgressItem, (user_id, key))
    if row is None:
        row = ProgressItem(user_id=user_id, key=key, status="not_started", summary="", checklist_state={})
        db.add(row)
    if status is not None:
        if status not in STATUS_LABELS:
            raise AppError(422, "invalid_status", "进度状态不合法")
        row.status = status
    if summary is not None:
        row.summary = summary
    if checklist_state is not None:
        merged = _validate_checklist_merge(key, checklist_state)
        current = dict(row.checklist_state or {})
        current.update(merged)
        row.checklist_state = current
    db.commit()
    db.refresh(row)
    return serialize_item(row, _materials_for_user(db, user_id))


def update_checklist(db: Session, user_id: str, key: str, checked: dict[str, Any]) -> dict[str, Any]:
    """合并更新某进度项的清单勾选状态并返回最新进度项。"""

    merged = _validate_checklist_merge(key, checked)
    row = db.get(ProgressItem, (user_id, key))
    if row is None:
        row = ProgressItem(user_id=user_id, key=key, status="not_started", summary="", checklist_state={})
        db.add(row)
    current = dict(row.checklist_state or {})
    current.update(merged)
    row.checklist_state = current
    row.updated_at = utcnow()
    db.commit()
    db.refresh(row)
    return serialize_item(row, _materials_for_user(db, user_id))


def _detect_type(data: bytes, extension: str, mime_type: str) -> tuple[str, str, str]:
    """校验扩展名、MIME 与文件魔数三者一致，返回 `(ext, mime, detected_type)`。"""

    ext = extension.lower().lstrip(".")
    mime = (mime_type or "").split(";")[0].strip().lower()
    if ext == "pdf":
        if not data.startswith(b"%PDF-"):
            raise AppError(422, "invalid_file_type", "文件内容与 PDF 扩展名不一致")
        if mime not in {"application/pdf", "application/x-pdf"}:
            raise AppError(422, "invalid_file_type", "文件类型与扩展名不一致")
        return "pdf", "application/pdf", "pdf"
    if ext == "png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AppError(422, "invalid_file_type", "文件内容与 PNG 扩展名不一致")
        if mime != "image/png":
            raise AppError(422, "invalid_file_type", "文件类型与扩展名不一致")
        return "png", "image/png", "png"
    if ext in {"jpg", "jpeg"}:
        if not data.startswith(b"\xff\xd8\xff"):
            raise AppError(422, "invalid_file_type", "文件内容与 JPEG 扩展名不一致")
        if mime not in {"image/jpeg", "image/jpg"}:
            raise AppError(422, "invalid_file_type", "文件类型与扩展名不一致")
        return "jpg", "image/jpeg", "jpeg"
    if ext == "docx":
        if not data.startswith(b"PK\x03\x04"):
            raise AppError(422, "invalid_file_type", "文件内容与 DOCX 扩展名不一致")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if "word/document.xml" not in archive.namelist():
                    raise AppError(422, "invalid_file_type", "DOCX 文件结构无效")
        except zipfile.BadZipFile as exc:
            raise AppError(422, "invalid_file_type", "DOCX 文件内容无法解析") from exc
        if mime != "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            raise AppError(422, "invalid_file_type", "文件类型与扩展名不一致")
        return "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    if ext == "doc":
        if not data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise AppError(422, "invalid_file_type", "文件内容与 DOC 扩展名不一致")
        if mime != "application/msword":
            raise AppError(422, "invalid_file_type", "文件类型与扩展名不一致")
        return "doc", "application/msword", "doc"
    raise AppError(422, "invalid_file_type", "不支持的文件类型")


def _sanitize_filename(filename: str) -> str:
    name = Path(str(filename or "").replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    if not name or name in {".", ".."}:
        raise AppError(422, "invalid_filename", "文件名无效")
    return name[:255]


def save_material(
    db: Session,
    user_id: str,
    key: str,
    *,
    slot: str,
    filename: str,
    mime_type: str,
    data: bytes,
    note: str = "",
) -> dict[str, Any]:
    """保存用户上传的进度材料：校验 key/slot/大小/类型/配额，私有目录存储并返回材料元数据。"""

    if key not in PROGRESS_KEYS:
        raise AppError(404, "progress_not_found", "未找到该保研进度项")
    if slot not in _template_for(key)["slots"]:
        raise AppError(422, "invalid_material_slot", "该进度项不支持此材料槽位")
    if not data:
        raise AppError(422, "empty_file", "上传文件不能为空")
    if len(data) > MAX_PROGRESS_FILE_BYTES:
        raise AppError(413, "file_too_large", "单个文件不能超过 10MB")
    original_filename = _sanitize_filename(filename)
    suffix = Path(original_filename).suffix
    if not suffix:
        raise AppError(422, "invalid_file_type", "文件需包含合法扩展名")
    ext, detected_mime, _kind = _detect_type(data, suffix, mime_type)
    if ext not in SLOT_TYPES.get(slot, ()):
        raise AppError(422, "invalid_file_type", "该槽位仅支持 " + "、".join(SLOT_TYPES.get(slot, ())).upper() + " 文件")
    existing = _materials_for_user(db, user_id)
    total_bytes = sum(int(m.size_bytes or 0) for m in existing)
    if total_bytes + len(data) > MAX_PROGRESS_USER_BYTES:
        raise AppError(413, "user_quota_exceeded", "个人材料总容量不能超过 100MB，请先删除不再需要的文件")
    slot_count = sum(1 for m in existing if m.progress_key == key and m.slot == slot)
    if slot_count >= MAX_SLOT_MATERIALS:
        raise AppError(413, "slot_quota_exceeded", f"该槽位最多保留 {MAX_SLOT_MATERIALS} 个文件，请先删除旧文件")
    material_id = str(uuid.uuid4())
    stored_filename = f"{material_id}.{ext}"
    directory = get_progress_materials_dir(user_id)
    directory.mkdir(parents=True, exist_ok=True)
    target_path = directory / stored_filename
    temp_path = directory / f"{material_id}.{ext}.tmp"
    material = ProgressMaterial(
        id=material_id,
        user_id=user_id,
        progress_key=key,
        slot=slot,
        original_filename=original_filename,
        stored_filename=stored_filename,
        mime_type=detected_mime,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        note=str(note or "").strip()[:500],
    )
    try:
        temp_path.write_bytes(data)
        os.replace(temp_path, target_path)
        db.add(material)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        for path in (temp_path, target_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        logger.warning("进度材料保存失败：%s", type(exc).__name__)
        raise AppError(500, "material_save_failed", "材料保存失败，请稍后重试") from exc
    db.refresh(material)
    return _serialize_material(material)


def get_owned_material(db: Session, user_id: str, material_id: str) -> ProgressMaterial:
    """读取当前用户未删除的材料元数据；不存在/非本人/已删除统一 404，避免泄露他人材料存在性。"""

    material = db.get(ProgressMaterial, material_id)
    if material is None or material.user_id != user_id or material.deleted_at is not None:
        raise AppError(404, "material_not_found", "材料不存在或已删除")
    return material


def material_file_path(material: ProgressMaterial) -> Path:
    """解析材料文件路径，拒绝任何路径分隔符或越权文件名。"""

    stored = material.stored_filename
    if not stored or Path(stored).name != stored or "/" in stored or "\\" in stored or ".." in stored:
        raise AppError(404, "material_not_found", "材料不存在或已删除")
    path = get_progress_materials_dir(material.user_id) / stored
    if not path.is_file():
        raise AppError(404, "material_not_found", "材料文件不存在或已删除")
    return path



def _detect_preview_type(material: ProgressMaterial, path: Path) -> tuple[str, str]:
    """按文件魔数、扩展名与存储 MIME 归一预览类型，兼容历史别名 MIME 与空值。"""

    try:
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        head = b""
    suffix = Path(material.original_filename or "").suffix.lower().lstrip(".")
    stored_mime = (material.mime_type or "").split(";")[0].strip().lower()
    if head.startswith(b"%PDF-"):
        return "application/pdf", "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpeg"
    if head.startswith(b"PK\x03\x04") and (suffix == "docx" or stored_mime.endswith("wordprocessingml.document")):
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    if stored_mime in {"application/x-pdf", "application/acrobat"}:
        return "application/pdf", "pdf"
    if stored_mime in {"image/jpg", "image/pjpeg"}:
        return "image/jpeg", "jpeg"
    if suffix == "pdf" or stored_mime == "application/pdf":
        return "application/pdf", "pdf"
    if suffix == "png":
        return "image/png", "png"
    if suffix in {"jpg", "jpeg"}:
        return "image/jpeg", "jpeg"
    if suffix == "docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    if suffix == "doc":
        return "application/msword", "doc"
    return stored_mime or "application/octet-stream", suffix or "other"


def preview_material(db: Session, user_id: str, material_id: str) -> tuple[Path | None, str, str]:
    """返回本人材料的预览方式：PDF/图片走原文件内联，DOCX/文本返回可读文本。"""

    material = get_owned_material(db, user_id, material_id)
    path = material_file_path(material)
    if not path.is_file():
        raise AppError(404, "material_not_found", "未找到该材料文件")
    mime, _kind = _detect_preview_type(material, path)
    if mime in {"application/pdf", "image/png", "image/jpeg"}:
        return path, mime, "file"
    text = extract_material_text(material)
    if not text:
        text = "该格式暂不支持浏览器内文本预览，请下载文件后查看。"
    return None, text, "text"

def delete_material(db: Session, user_id: str, material_id: str) -> dict[str, Any]:
    """软删除本人材料并清理磁盘文件；非本人/不存在 404。"""

    material = get_owned_material(db, user_id, material_id)
    material.deleted_at = utcnow()
    db.commit()
    try:
        path = get_progress_materials_dir(material.user_id) / material.stored_filename
        if path.is_file() and Path(material.stored_filename).name == material.stored_filename:
            path.unlink(missing_ok=True)
    except OSError:
        logger.warning("进度材料物理文件清理失败，material_id=%s", material.id)
    return {"ok": True, "id": material.id}
