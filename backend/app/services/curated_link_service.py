"""私人评价链接（原精选链接模块）服务：种子加载、字段校验、统一序列化、导入与旧公开链接重分类。

精选链接模块改造后承载私人评价链接：默认种子文件为 `data/knowledge/private_review_links.json`（默认空清单），
旧公开精选链接 `curated_links.json` 仅作为重分类迁移来源保留，不再自动导入。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError
from app.db.models import CuratedLink, KnowledgeEntry, utcnow
from app.services.credibility import CREDIBILITY_LABELS, VALID_CREDIBILITIES
from app.services import contact_service, file_import_service
from app.services.credential_service import redact_sensitive, safe_public_url, validate_external_url

logger = logging.getLogger("yantu.curated_links")

# 访问状态枚举与中文标注：用于公开页面与测试断言
VALID_ACCESS_STATUS = {"public", "login_required", "invalid", "unverified"}
ACCESS_STATUS_LABELS: dict[str, str] = {
    "public": "公开可访问",
    "login_required": "需登录后访问",
    "invalid": "链接已失效/无法访问",
    "unverified": "尚未逐一核验",
}
VALID_DISPLAY_STATUS = {"visible", "hidden", "offline"}
DISPLAY_STATUS_LABELS: dict[str, str] = {
    "visible": "展示中",
    "hidden": "已隐藏",
    "offline": "已下架",
}

# 线程安全的种子文件缓存：键为 (解析路径, mtime_ns, size)，文件变化/缺失自动失效
_SEED_CACHE: dict[tuple[str, int | None, int | None], tuple[list[dict[str, Any]], dict[str, Any]]] = {}
_SEED_CACHE_LOCK = threading.Lock()
_SEED_CACHE_MAX = 16

# 学生端可见字段中不应保留的核验过程措辞与核验标签（核验记录保留在后台 note/credibility）
_VERIFICATION_DISPLAY_RE = re.compile(
    r"官方核验|只读抽检|抽检可达|实测公开可达|四类核验|核验通过|待核验|信息暂缺"
)
_CRAWL_NOTE_PROCESS_RE = re.compile(r"；?\s*已通过[^；。]*核验")


def _clean_link_display_wording(source_note: str, tags: list[str]) -> tuple[str, list[str]]:
    """清理精选链接学生端展示字段中的核验过程措辞与核验标签，其余字段保持不变。"""

    cleaned = re.sub(r"；\s*\d{4}-\d{2}-\d{2}\s*只读抽检可达，", "，", str(source_note or ""))
    cleaned = re.sub(r"；\s*\d{4}-\d{2}-\d{2}\s*实测公开可达并通过四类核验。", "。", cleaned)
    cleaned = _CRAWL_NOTE_PROCESS_RE.sub("", cleaned).strip()
    new_tags = [
        str(tag)
        for tag in (tags or [])
        if str(tag).strip() != "官方核验" and not _VERIFICATION_DISPLAY_RE.search(str(tag))
    ]
    return cleaned, new_tags


# 种子文件核验口径常量（当文件不可读时作为公开 meta 的兜底说明）
DEFAULT_VERIFICATION_NOTE = (
    "链接清单仅收录公开可核对的官方或权威来源页面；标注“需登录后访问”的链接需自行登录，"
    "标注“链接已失效/无法访问”的链接仅作存档记录，请以目标站点最新状态为准。"
)


def _parse_updated_date(value: Any) -> str | None:
    """校验更新日期为 YYYY-MM-DD；空值返回 None，格式非法抛 422。"""

    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise AppError(422, "invalid_date", "updated_date 需为 YYYY-MM-DD 格式") from exc
    return text


VALID_ENTRY_KINDS = {"link", "teacher_review", "department_com"}
ENTRY_KIND_LABELS: dict[str, str] = {
    "link": "链接",
    "teacher_review": "导师评价",
    "department_com": "院校评价",
}

# 导师评价学生端只展示必要字段；考核结果/来源记录/列纠正/联系方式说明等内部字段一律不再对外输出
TEACHER_REVIEW_PUBLIC_PAYLOAD_KEYS = {
    "title", "职称", "人才帽子", "风评", "summary", "lab", "recent_publications", "recruitment_info"
}
DEPARTMENT_COM_PUBLIC_PAYLOAD_KEYS = {"强弱com"}
# 评价正文统一长度上限（站点分点合并后的整条评价可能超过 1000 字）
MAX_REVIEW_TEXT_LENGTH = 10000


def public_review_payload(entry_kind: str | None, raw: Any) -> dict[str, Any]:
    """按评价类型过滤 review_payload，只保留允许公开展示的字段。"""

    if not isinstance(raw, dict):
        return {}
    if entry_kind == "teacher_review":
        allowed = TEACHER_REVIEW_PUBLIC_PAYLOAD_KEYS
    elif entry_kind == "department_com":
        allowed = DEPARTMENT_COM_PUBLIC_PAYLOAD_KEYS
    else:
        return {
            str(k): v for k, v in raw.items()
            if not str(k).startswith("_") and v not in (None, "")
        }
    return {
        str(k): v for k, v in raw.items()
        if str(k) in allowed and v not in (None, "", [], {})
    }


def _internal_review_url(builtin_key: str | None, *parts: str) -> str:
    """评价条目无外链时的内部稳定 URL（不对外输出），满足数据库唯一非空约束。"""

    seed = builtin_key or hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]
    return f"review:{seed}"


def validate_link_payload(
    payload: dict[str, Any], *, existing: CuratedLink | None = None, partial: bool = False
) -> dict[str, Any]:
    """校验并归一精选链接/评价字段。

    - `link` 类型保持原必填规则：title、url、source_name、credibility，且 applicable_year 或 updated_date 至少其一；
    - `teacher_review` / `department_com` 评价类型允许无外部 URL：需 school +（teacher 或 college）或 college，
      url 为空时写入内部稳定键；附件/用户评价不得标记为 official_verified；
    - homepage_url 仅允许 http/https；public_contact 保留用户提供的公开联系方式；review_payload 过滤下划线开头内部键。
    """

    data = dict(payload or {})
    result: dict[str, Any] = {}

    existing_kind = getattr(existing, "entry_kind", None) if existing is not None else None
    if "entry_kind" in data or not partial:
        entry_kind = str(data.get("entry_kind") or existing_kind or "link").strip()
        if entry_kind not in VALID_ENTRY_KINDS:
            raise AppError(422, "invalid_entry_kind", "评价类型不合法，仅支持链接/导师评价/院校节奏")
        result["entry_kind"] = entry_kind
    final_kind = result.get("entry_kind") or existing_kind or "link"

    if "title" in data or not partial:
        title = str(data.get("title") or "").strip()
        if not title or len(title) > 250:
            raise AppError(422, "validation_error", "标题不能为空且不超过 250 字符")
        result["title"] = title
    if "source_name" in data or not partial:
        source_name = str(data.get("source_name") or "").strip()
        if not source_name:
            raise AppError(422, "validation_error", "来源说明（source_name）不能为空")
        result["source_name"] = source_name[:120]
    if "url" in data or not partial:
        raw_url = str(data.get("url") or "").strip()
        if final_kind == "link":
            result["url"] = validate_external_url(raw_url, "url")
        elif raw_url:
            if raw_url.startswith("review:"):
                result["url"] = raw_url[:512]
            else:
                result["url"] = validate_external_url(raw_url, "url")
        else:
            key_seed = str(data.get("builtin_key") or getattr(existing, "builtin_key", None) or "").strip()
            result["url"] = _internal_review_url(
                key_seed or None,
                str(result.get("title") or getattr(existing, "title", "")),
                str(result.get("school") or getattr(existing, "school", "") or ""),
                str(result.get("teacher") or getattr(existing, "teacher", "") or ""),
            )
    if "source_note" in data:
        result["source_note"] = str(data.get("source_note") or "").strip()[:1000]
    elif not partial:
        result["source_note"] = ""
    if "note" in data:
        result["note"] = str(data.get("note") or "").strip()[:1000]
    elif not partial:
        result["note"] = ""
    if "applicable_year" in data:
        value = data.get("applicable_year")
        if value in (None, ""):
            result["applicable_year"] = None
        else:
            try:
                year = int(value)
            except (TypeError, ValueError) as exc:
                raise AppError(422, "invalid_year", "applicable_year 需为 2000-2100 的整数年份") from exc
            if not 2000 <= year <= 2100:
                raise AppError(422, "invalid_year", "applicable_year 需为 2000-2100 的整数年份")
            result["applicable_year"] = year
    if "updated_date" in data:
        result["updated_date"] = _parse_updated_date(data.get("updated_date"))
    if "credibility" in data or not partial:
        credibility = str(data.get("credibility") or "pending_verification").strip()
        if credibility not in VALID_CREDIBILITIES:
            raise AppError(422, "invalid_credibility", "可信度标记不合法，需使用系统规定的五类枚举")
        if final_kind in {"teacher_review", "department_com"} and credibility == "official_verified":
            raise AppError(422, "invalid_credibility", "评价条目不得标记为官方已核验")
        result["credibility"] = credibility
    if "access_status" in data or not partial:
        access_status = str(data.get("access_status") or "unverified").strip()
        if access_status not in VALID_ACCESS_STATUS:
            raise AppError(422, "invalid_access_status", "访问状态不合法")
        result["access_status"] = access_status
    if "display_status" in data or not partial:
        display_status = str(data.get("display_status") or "visible").strip()
        if display_status not in VALID_DISPLAY_STATUS:
            raise AppError(422, "invalid_display_status", "展示状态不合法")
        result["display_status"] = display_status
    if "tags" in data:
        tags = data.get("tags") or []
        if not isinstance(tags, list):
            raise AppError(422, "validation_error", "tags 需为字符串数组")
        result["tags"] = [str(tag).strip() for tag in tags if str(tag).strip()][:20]
    elif not partial:
        result["tags"] = []
    for key, limit in (
        ("school", 128), ("college", 128), ("teacher", 128), ("direction", 512), ("degree", 64),
    ):
        if key in data:
            raw_value = data.get(key)
            result[key] = (str(raw_value).strip()[:limit] or None) if raw_value not in (None, "") else None
        elif not partial:
            result[key] = None
    if "teacher_title" in data:
        raw_title = data.get("teacher_title")
        result["teacher_title"] = (str(raw_title).strip()[:64] or None) if raw_title not in (None, "") else None
    if "homepage_url" in data or not partial:
        raw_home = data.get("homepage_url")
        if raw_home in (None, ""):
            result["homepage_url"] = None
        else:
            result["homepage_url"] = validate_external_url(str(raw_home).strip(), "homepage_url")
    if "public_contact" in data or not partial:
        raw_contact = data.get("public_contact")
        if raw_contact in (None, ""):
            result["public_contact"] = None
        else:
            # 导师评价的联系方式用于学生联系导师：保留用户提供的完整公开邮箱/联系方式，不做掩码
            result["public_contact"] = str(raw_contact).strip()[:512] or None
    if "review_payload" in data:
        raw_payload = data.get("review_payload")
        if raw_payload in (None, ""):
            result["review_payload"] = {}
        elif not isinstance(raw_payload, dict):
            raise AppError(422, "validation_error", "review_payload 需为对象")
        else:
            result["review_payload"] = {
                str(k).strip()[:64]: v
                for k, v in raw_payload.items()
                if str(k).strip() and not str(k).startswith("_")
            }
    elif not partial:
        result["review_payload"] = {}
    if "teacher_title" in data:
        base_payload = (
            result.get("review_payload")
            if "review_payload" in result
            else (getattr(existing, "review_payload", None) if existing is not None else {})
        )
        payload_for_title = dict(base_payload or {})
        title_value = str(data.get("teacher_title") or "").strip()[:64]
        if title_value:
            payload_for_title["title"] = title_value
        elif final_kind == "teacher_review":
            payload_for_title.pop("title", None)
        result["review_payload"] = payload_for_title
    if "mentor_id" in data:
        raw_mentor_id = data.get("mentor_id")
        if raw_mentor_id in (None, ""):
            result["mentor_id"] = None
        else:
            result["mentor_id"] = str(raw_mentor_id).strip()[:128] or None
    elif not partial:
        result["mentor_id"] = None
    if "extra_fields" in data:
        raw_extra = data.get("extra_fields")
        if raw_extra in (None, ""):
            result["extra_fields"] = {}
        elif not isinstance(raw_extra, dict):
            raise AppError(422, "validation_error", "extra_fields 需为对象")
        else:
            result["extra_fields"] = {
                str(k).strip()[:64]: v for k, v in raw_extra.items() if str(k).strip()
            }
    elif not partial:
        result["extra_fields"] = {}

    # 评价类型业务校验：必须能定位到学校与导师/学院
    if final_kind in {"teacher_review", "department_com"}:
        final_school = result.get("school", getattr(existing, "school", None) if existing is not None else None)
        final_teacher = result.get("teacher", getattr(existing, "teacher", None) if existing is not None else None)
        final_college = result.get("college", getattr(existing, "college", None) if existing is not None else None)
        if not final_school:
            raise AppError(422, "validation_error", "评价条目必须填写学校")
        if final_kind == "teacher_review" and not (final_teacher or final_college):
            raise AppError(422, "validation_error", "导师评价需填写导师姓名或学院")
        if final_kind == "department_com" and not final_college:
            raise AppError(422, "validation_error", "院校节奏评价需填写院系")

    # 新建时必须至少提供适用年份或更新日期，避免链接缺少时效标注
    if not partial:
        if result.get("applicable_year") is None and not result.get("updated_date"):
            raise AppError(422, "validation_error", "适用年份（applicable_year）与更新日期（updated_date）至少填写一项")
    elif existing is not None:
        final_year = result.get("applicable_year", existing.applicable_year)
        final_date = result.get("updated_date", existing.updated_date)
        if final_year is None and not final_date:
            raise AppError(422, "validation_error", "适用年份（applicable_year）与更新日期（updated_date）至少填写一项")
    return result


def serialize_link(link: CuratedLink, *, include_internal: bool = False) -> dict[str, Any]:
    """将 CuratedLink ORM 对象序列化为接口响应（含可信度与访问状态中文标注）。

    `include_internal=True` 仅用于运营控制台，返回 builtin_key / manual_override 等后台字段；
    公开接口不暴露内部键与人工标记。
    """

    entry_kind = getattr(link, "entry_kind", None) or "link"
    raw_contact = getattr(link, "public_contact", None)
    public_contact = str(raw_contact).strip()[:512] if raw_contact not in (None, "") else None
    payload = {
        "entry_kind": entry_kind,
        "entry_kind_label": ENTRY_KIND_LABELS.get(entry_kind, "评价"),
        "homepage_url": safe_public_url(getattr(link, "homepage_url", None)),
        "public_contact": public_contact,
        "mentor_id": getattr(link, "mentor_id", None),
        "review_payload": public_review_payload(entry_kind, getattr(link, "review_payload", None)),
        "id": link.id,
        "title": link.title,
        "url": safe_public_url(link.url),
        "source_name": link.source_name,
        "source_note": link.source_note,
        "applicable_year": link.applicable_year,
        "updated_date": link.updated_date,
        "credibility": link.credibility,
        "credibility_label": CREDIBILITY_LABELS.get(link.credibility, "【待核验】"),
        "note": link.note,
        "tags": link.tags or [],
        "access_status": link.access_status,
        "access_status_label": ACCESS_STATUS_LABELS.get(link.access_status, "尚未逐一核验"),
        "display_status": link.display_status,
        "display_status_label": DISPLAY_STATUS_LABELS.get(link.display_status, link.display_status),
        "school": getattr(link, "school", None),
        "college": getattr(link, "college", None),
        "teacher": getattr(link, "teacher", None),
        "direction": getattr(link, "direction", None),
        "degree": getattr(link, "degree", None),
        "teacher_title": (
            str((getattr(link, "review_payload", None) or {}).get("title") or "")[:64] or None
        ) if isinstance(getattr(link, "review_payload", None), dict) else None,
        "extra_fields": {
            str(k): v for k, v in (getattr(link, "extra_fields", None) or {}).items()
            if not str(k).startswith("_")
        } if isinstance(getattr(link, "extra_fields", None), dict) else {},
        "source_batch": getattr(link, "import_batch_id", None),
        "import_batch_id": getattr(link, "import_batch_id", None),
        "created_at": link.created_at.isoformat() if link.created_at else None,
        "updated_at": link.updated_at.isoformat() if link.updated_at else None,
    }
    if include_internal:
        created_by = str(link.created_by or "").strip()
        updated_by = str(link.updated_by or "").strip()
        if created_by.startswith("student:"):
            origin = "student"
            origin_label = "学生提交"
            submitter = created_by.split(":", 1)[1].strip() or None
        elif created_by in {"seed", "builtin"}:
            origin = "builtin"
            origin_label = "内置数据"
            submitter = None
        elif created_by == "import" or created_by.startswith("import:"):
            origin = "import"
            origin_label = "批量导入"
            submitter = None
        elif created_by == "admin_manual" or created_by.startswith("crawl:"):
            origin = "crawl"
            origin_label = "抓取入库"
            submitter = None
        elif created_by.startswith(("migration:", "system:")):
            origin = "system"
            origin_label = "系统维护"
            submitter = None
        elif created_by:
            origin = "admin"
            origin_label = "管理员创建"
            submitter = None
        else:
            origin = "unknown"
            origin_label = "来源未知"
            submitter = None
        payload["builtin_key"] = getattr(link, "builtin_key", None)
        payload["manual_override"] = bool(getattr(link, "manual_override", False))
        payload["internal_url"] = link.url if str(link.url or "").startswith("review:") else None
        payload["created_by"] = created_by or None
        payload["updated_by"] = updated_by or None
        payload["source_origin"] = origin
        payload["source_origin_label"] = origin_label
        payload["submitted_by_username"] = submitter
    return payload


PRIVATE_REVIEW_NOTE = (
    "导师评价内容来自仓库内置附件整理、学生提交与运营控制台维护，内容为个人经验分享，仅供参考，请自行判断并与官方通知核对。"
)


def _default_seed_meta() -> dict[str, Any]:
    """种子文件缺失/非法时的兜底 meta。"""

    return {
        "verified_at": None,
        "latest_verified_at": None,
        "verification_note": PRIVATE_REVIEW_NOTE,
    }


def load_seed_file(path: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """读取精选链接种子文件，返回 (链接列表, 元信息)；按 (路径, mtime_ns, size) 缓存并自动失效。

    文件缺失或非法时返回空列表并不抛错；缺失/解析失败结果同样缓存，避免每次请求重复打日志。
    返回深拷贝，防止调用方修改污染缓存。
    """

    settings = get_settings()
    requested = Path(path or settings.private_review_links_file).expanduser()
    file_path = requested
    if not file_path.is_absolute():
        candidates = [Path.cwd() / file_path, Path(__file__).resolve().parents[3] / file_path]
        resolved = next((item for item in candidates if item.is_file()), None)
        if resolved is not None:
            file_path = resolved
    cache_key: tuple[str, int | None, int | None]
    try:
        stat = file_path.stat()
        cache_key = (str(file_path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        cache_key = (str(file_path), None, None)

    with _SEED_CACHE_LOCK:
        cached = _SEED_CACHE.get(cache_key)
    if cached is not None:
        # 缓存值为只读共享对象，调用方不得修改；避免每次请求深拷贝整份种子数据
        return cached[0], cached[1]

    links: list[Any] = []
    meta: dict[str, Any] = _default_seed_meta()
    if cache_key[1] is None:
        logger.warning("精选链接种子文件不存在：%s（将跳过种子导入，不影响启动）", file_path)
    else:
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("精选链接种子文件无法解析：%s（%s）", file_path, redact_sensitive(str(exc)))
        else:
            if isinstance(raw, dict):
                links = raw.get("links") or raw.get("items") or []
                meta = {
                    "verified_at": raw.get("verified_at"),
                    "latest_verified_at": raw.get("latest_verified_at"),
                    "verification_note": raw.get("verification_note") or DEFAULT_VERIFICATION_NOTE,
                }
            elif isinstance(raw, list):
                links, meta = raw, _default_seed_meta()
    result = (links if isinstance(links, list) else [], meta)
    with _SEED_CACHE_LOCK:
        if len(_SEED_CACHE) >= _SEED_CACHE_MAX:
            _SEED_CACHE.clear()
        _SEED_CACHE[cache_key] = result
    return result[0], result[1]


def seed_curated_links(db: Session) -> int:
    """当 `curated_links` 表为空时导入种子文件条目；返回成功导入条数，非法条目跳过并记录告警。"""

    existing = db.scalar(select(func.count()).select_from(CuratedLink)) or 0
    if existing > 0:
        return 0
    links, _meta = load_seed_file()
    inserted = 0
    seen_urls: set[str] = set()
    for item in links:
        try:
            if not isinstance(item, dict):
                raise AppError(422, "validation_error", "条目需为对象")
            data = validate_link_payload(item, partial=False)
            if data["url"] in seen_urls:
                logger.warning("精选链接种子存在重复 URL，已跳过：%s", data["url"])
                continue
            seen_urls.add(data["url"])
            link = CuratedLink(
                title=data["title"],
                url=data["url"],
                source_name=data["source_name"],
                source_note=data.get("source_note", ""),
                applicable_year=data.get("applicable_year"),
                updated_date=data.get("updated_date"),
                credibility=data["credibility"],
                note=data.get("note", ""),
                tags=data.get("tags", []),
                access_status=data["access_status"],
                display_status=data["display_status"],
                school=data.get("school"),
                college=data.get("college"),
                teacher=data.get("teacher"),
                direction=data.get("direction"),
                degree=data.get("degree"),
                extra_fields=data.get("extra_fields", {}),
                mentor_id=data.get("mentor_id"),
                created_by="seed",
                updated_by="seed",
            )
            db.add(link)
            inserted += 1
        except AppError as exc:
            logger.warning("精选链接种子条目无效，已跳过：%s", exc.message)
    if inserted:
        db.commit()
        logger.info("已导入精选链接种子 %d 条", inserted)
    return inserted


def sync_missing_seed_curated_links(db: Session) -> int:
    """幂等增量同步种子中尚未存在于数据库的链接，并清理既有展示字段的核验过程措辞。

    - 既有 `seed_curated_links` 保持“空表才导入”的语义不变；
    - 本函数追加数据库中 URL 完全不存在的新种子条目，`created_by="seed"`；
    - 既有条目（含人工 `hidden`/`offline`、管理员编辑的备注或抓取发布）的状态、后台 `note`
      与 `credibility` 一律不修改/不恢复；仅对仍由种子或抓取维护的条目清理学生端可见的
      `source_note`/`tags` 核验过程措辞；
    - 单个条目校验失败跳过并记录告警，不阻断启动。
    """

    links, _meta = load_seed_file()
    existing_urls: set[str] = set(db.scalars(select(CuratedLink.url)).all())
    seed_rows_by_url = {
        row.url: row
        for row in db.scalars(
            select(CuratedLink).where(
                CuratedLink.created_by == "seed", CuratedLink.updated_by == "seed"
            )
        ).all()
    }
    inserted = 0
    cleaned_existing = 0
    for item in links:
        try:
            if not isinstance(item, dict):
                raise AppError(422, "validation_error", "条目需为对象")
            data = validate_link_payload(item, partial=False)
            if data["url"] in existing_urls:
                row = seed_rows_by_url.get(data["url"])
                if row is not None:
                    expected_note = data.get("source_note", "")
                    new_note, new_tags = _clean_link_display_wording(row.source_note, row.tags or [])
                    if expected_note and _VERIFICATION_DISPLAY_RE.search(row.source_note or ""):
                        new_note = expected_note
                    if new_note != (row.source_note or "") or new_tags != (row.tags or []):
                        row.source_note = new_note
                        row.tags = new_tags
                        row.updated_at = utcnow()
                        cleaned_existing += 1
                continue
            existing_urls.add(data["url"])
            link = CuratedLink(
                title=data["title"],
                url=data["url"],
                source_name=data["source_name"],
                source_note=data.get("source_note", ""),
                applicable_year=data.get("applicable_year"),
                updated_date=data.get("updated_date"),
                credibility=data["credibility"],
                note=data.get("note", ""),
                tags=data.get("tags", []),
                access_status=data["access_status"],
                display_status=data["display_status"],
                school=data.get("school"),
                college=data.get("college"),
                teacher=data.get("teacher"),
                direction=data.get("direction"),
                degree=data.get("degree"),
                extra_fields=data.get("extra_fields", {}),
                mentor_id=data.get("mentor_id"),
                created_by="seed",
                updated_by="seed",
            )
            db.add(link)
            inserted += 1
        except AppError as exc:
            logger.warning("精选链接增量种子条目无效，已跳过：%s", exc.message)
    # 仍由抓取维护的既有条目同步清理展示字段，后台核验记录 note/credibility 保留
    crawl_rows = db.scalars(
        select(CuratedLink).where(CuratedLink.updated_by.like("crawl:%"))
    ).all()
    for row in crawl_rows:
        new_note, new_tags = _clean_link_display_wording(row.source_note, row.tags or [])
        if new_note != (row.source_note or "") or new_tags != (row.tags or []):
            row.source_note = new_note
            row.tags = new_tags
            row.updated_at = utcnow()
            cleaned_existing += 1
    if inserted or cleaned_existing:
        db.commit()
        if inserted:
            logger.info("已增量同步精选链接种子 %d 条", inserted)
        if cleaned_existing:
            logger.info("已清理精选链接展示字段核验过程措辞 %d 条", cleaned_existing)
    return inserted


def seed_meta() -> dict[str, Any]:
    """返回公开接口使用的链接核验口径说明与最近核验日期（含增量核验加法字段）。"""

    _links, meta = load_seed_file()
    verified_at = meta.get("verified_at")
    return {
        "verified_at": verified_at,
        "latest_verified_at": meta.get("latest_verified_at") or verified_at,
        "verification_note": meta.get("verification_note") or PRIVATE_REVIEW_NOTE,
        "access_status_labels": ACCESS_STATUS_LABELS,
        "module": "reviews",
        "module_label": "导师评价",
        "legacy_module": "private_review_links",
        "entry_kind_labels": ENTRY_KIND_LABELS,
    }


# ======================================================================================
# 内置评价种子（四份附件归一化产物）与运营只读同步信息
# ======================================================================================

_REVIEW_CACHE: dict[tuple[str, int | None, int | None], dict[str, Any]] = {}
_REVIEW_CACHE_LOCK = threading.Lock()


def _review_cache_key(file_path: Path) -> tuple[str, int | None, int | None]:
    try:
        stat = file_path.stat()
        return (str(file_path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (str(file_path), None, None)


def load_review_entries(path: str | None = None) -> dict[str, Any]:
    """读取内置评价数据文件（data/knowledge/reviews/review_entries.json），缺失/非法时返回空结构。

    按文件 (路径, mtime_ns, size) 缓存并返回只读共享对象，读取不再深拷贝整份大对象。
    """

    settings = get_settings()
    requested = Path(path or getattr(settings, "review_entries_file", "./data/knowledge/reviews/review_entries.json")).expanduser()
    file_path = requested
    if not file_path.is_absolute():
        candidates = [Path.cwd() / file_path, Path(__file__).resolve().parents[3] / file_path]
        resolved = next((item for item in candidates if item.is_file()), None)
        if resolved is not None:
            file_path = resolved
    cache_key = _review_cache_key(file_path)
    with _REVIEW_CACHE_LOCK:
        cached = _REVIEW_CACHE.get(cache_key)
    if cached is not None:
        return cached
    empty: dict[str, Any] = {"schema_version": None, "updated_at": None, "items": [], "source_summary": {}}
    if cache_key[1] is None:
        logger.warning("内置评价数据文件不存在：%s（跳过内置评价同步，不影响启动）", file_path)
        result = empty
    else:
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                result = raw
            else:
                logger.warning("内置评价数据文件结构非法：%s", file_path)
                result = empty
        except (OSError, ValueError) as exc:
            logger.warning("内置评价数据文件无法解析：%s（%s）", file_path, redact_sensitive(str(exc)))
            result = empty
    with _REVIEW_CACHE_LOCK:
        if len(_REVIEW_CACHE) >= _SEED_CACHE_MAX:
            _REVIEW_CACHE.clear()
        _REVIEW_CACHE[cache_key] = result
    return result


def review_entries_cache_token() -> tuple[str, int | None, int | None]:
    """返回内置评价文件当前状态标识，供响应缓存键使用。"""

    settings = get_settings()
    requested = Path(
        getattr(settings, "review_entries_file", "./data/knowledge/reviews/review_entries.json")
    ).expanduser()
    file_path = requested
    if not file_path.is_absolute():
        candidates = [Path.cwd() / file_path, Path(__file__).resolve().parents[3] / file_path]
        resolved = next((item for item in candidates if item.is_file()), None)
        if resolved is not None:
            file_path = resolved
    return _review_cache_key(file_path)


def seed_file_cache_token(path: str | None = None) -> tuple[str, int | None, int | None]:
    """返回精选链接种子文件当前状态标识，供响应缓存键使用。"""

    settings = get_settings()
    requested = Path(path or settings.private_review_links_file).expanduser()
    file_path = requested
    if not file_path.is_absolute():
        candidates = [Path.cwd() / file_path, Path(__file__).resolve().parents[3] / file_path]
        resolved = next((item for item in candidates if item.is_file()), None)
        if resolved is not None:
            file_path = resolved
    return _review_cache_key(file_path)


# 历史版本曾把实验室代号（palm/colab/一室）当成导师姓名写入内置评价；
# 新数据文件保留稳定 canonical builtin_key，并在启动同步时下架这些可确认的重复旧行。
LEGACY_BUILTIN_REVIEW_ALIASES: dict[str, str] = {
    "a238d24936881dbcd1bf": "040a3e530cfa4801c82d",  # 东南大学 徐宁（palm）
    "0245da7d7d530d03a01a": "4a04ae3751c13716409f",  # 北京航空航天大学 刘偲（colab）
    "86761113cc83746c293b": "126b1833df546bca7bfe",  # 沈阳自动化研究所 范慧杰（一室）
}


def _retire_legacy_duplicate_reviews(db: Session) -> int:
    """下架历史“实验室代号被当作姓名”的重复内置评价。

    仅在 canonical 记录仍可见、学校一致且 canonical.name == legacy.college（姓名/实验室错位）
    时执行；人工维护或已离线记录不触碰。
    """

    retired = 0
    for canonical_key, legacy_key in LEGACY_BUILTIN_REVIEW_ALIASES.items():
        canonical = db.scalar(select(CuratedLink).where(CuratedLink.builtin_key == canonical_key))
        legacy = db.scalar(select(CuratedLink).where(CuratedLink.builtin_key == legacy_key))
        if canonical is None or legacy is None:
            continue
        if canonical.display_status != "visible":
            continue
        if str(getattr(legacy, "created_by", "") or "") != "builtin" or bool(getattr(legacy, "manual_override", False)):
            continue
        if legacy.display_status != "visible":
            continue
        legacy_school = str(legacy.school or "").strip()
        canonical_school = str(canonical.school or "").strip()
        school_aliases = {"沈阳自动化研究所": "中国科学院沈阳自动化研究所"}
        if school_aliases.get(legacy_school, legacy_school) != canonical_school or not canonical.teacher:
            continue
        if (legacy.college or "").strip() != (canonical.teacher or "").strip():
            continue
        legacy.display_status = "offline"
        legacy.note = "已被规范化后的同名导师评价取代，系统自动下架。"
        legacy.updated_at = utcnow()
        retired += 1
    return retired


def seed_builtin_reviews(db: Session) -> dict[str, int]:
    """按 builtin_key 幂等补缺导入内置评价；已存在条目（含人工编辑/隐藏/下架）一律不覆盖。

    性能：全量站点评价（约 4.2 万条）启动时先一次性预加载既有 builtin_key 与 URL，
    循环内不再逐条 SELECT，避免 SQLite 上每次启动数万次查询导致健康检查超时。
    """

    data = load_review_entries()
    items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
    existing_by_key: dict[str, CuratedLink] = {}
    for row in db.scalars(
        select(CuratedLink)
        .where(CuratedLink.builtin_key.is_not(None))
        .order_by(CuratedLink.id.asc())
    ).all():
        key_value = str(row.builtin_key or "").strip()
        if key_value:
            existing_by_key.setdefault(key_value, row)
    existing_urls = {
        str(url)
        for url in db.scalars(select(CuratedLink.url).where(CuratedLink.url.is_not(None))).all()
        if url
    }

    inserted = 0
    updated = 0
    skipped = 0
    failed = 0
    for item in items:
        try:
            if not isinstance(item, dict):
                raise AppError(422, "validation_error", "条目需为对象")
            key = str(item.get("builtin_key") or "").strip()
            if not key or len(key) > 128:
                raise AppError(422, "validation_error", "缺少有效的 builtin_key")
            existing = existing_by_key.get(key)
            payload = dict(item)
            payload.setdefault("entry_kind", "teacher_review")
            payload.setdefault("source_name", "用户提供附件整理")
            payload.setdefault("credibility", "pending_verification")
            payload.setdefault("updated_date", data.get("updated_at"))
            if existing is not None:
                # 运营人工编辑/隐藏/下架过的条目一律不覆盖；未人工改动的内置条目随数据文件刷新展示字段
                if existing.manual_override or existing.created_by != "builtin":
                    skipped += 1
                    continue
                refreshed = validate_link_payload(payload, partial=False)
                changed = False
                # 数据文件未显式提供 mentor_id 时保留既有绑定，避免每次启动把已挂接的导师清空
                explicit_mentor_id = str(payload.get("mentor_id") or "").strip() or None
                for field in (
                    "title", "source_note", "note", "tags", "school", "college", "teacher",
                    "direction", "public_contact", "review_payload",
                ):
                    new_value = refreshed.get(field)
                    if getattr(existing, field) != new_value:
                        setattr(existing, field, new_value)
                        changed = True
                if explicit_mentor_id and existing.mentor_id != explicit_mentor_id:
                    existing.mentor_id = explicit_mentor_id
                    changed = True
                if changed:
                    existing.updated_at = utcnow()
                    updated += 1
                else:
                    skipped += 1
                continue
            validated = validate_link_payload(payload, partial=False)
            internal_url = _internal_review_url(key)
            if internal_url in existing_urls:
                skipped += 1
                continue
            link = CuratedLink(
                title=validated["title"],
                url=internal_url,
                source_name=validated["source_name"],
                source_note=validated.get("source_note", ""),
                applicable_year=validated.get("applicable_year"),
                updated_date=validated.get("updated_date"),
                credibility=validated["credibility"],
                note=validated.get("note", ""),
                tags=validated.get("tags", []),
                access_status=validated["access_status"],
                display_status=validated["display_status"],
                school=validated.get("school"),
                college=validated.get("college"),
                teacher=validated.get("teacher"),
                direction=validated.get("direction"),
                degree=validated.get("degree"),
                extra_fields=validated.get("extra_fields", {}),
                entry_kind=validated["entry_kind"],
                builtin_key=key,
                homepage_url=validated.get("homepage_url"),
                public_contact=validated.get("public_contact"),
                manual_override=False,
                review_payload=validated.get("review_payload", {}),
                mentor_id=validated.get("mentor_id"),
                created_by="builtin",
                updated_by="builtin",
            )
            db.add(link)
            existing_by_key[key] = link
            existing_urls.add(internal_url)
            inserted += 1
        except AppError as exc:
            failed += 1
            logger.warning("内置评价条目无效，已跳过：%s", exc.message)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            logger.warning("内置评价条目处理失败，已跳过：%s", redact_sensitive(str(exc)))
    retired = _retire_legacy_duplicate_reviews(db)
    if inserted or updated or retired:
        db.commit()
        logger.info(
            "已同步内置评价 %d 条（刷新 %d 条，跳过 %d 条，下架历史重复 %d 条）",
            inserted,
            updated,
            skipped,
            retired,
        )
    return {
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "retired_legacy_duplicates": retired,
    }

def review_sync_info() -> dict[str, Any]:
    """运营控制台只读信息：内置评价文件版本、条目数与构建日期（不返回条目正文）。"""

    data = load_review_entries()
    items = data.get("items") or []
    return {
        "schema_version": data.get("schema_version"),
        "updated_at": data.get("updated_at"),
        "total": len(items),
        "teacher_review_count": sum(1 for item in items if isinstance(item, dict) and item.get("entry_kind") == "teacher_review"),
        "department_com_count": sum(1 for item in items if isinstance(item, dict) and item.get("entry_kind") == "department_com"),
        "source_summary": data.get("source_summary") or {},
    }


# ======================================================================================
# 学生提交导师评价（用户在知识库中心自行补充）
# ======================================================================================


def create_student_teacher_review(
    db: Session,
    user: Any,
    *,
    school: str,
    college: str = "",
    teacher: str = "",
    teacher_title: str = "",
    direction: str = "",
    public_contact: str = "",
    profile_source: str = "",
    summary: str = "",
    lab: str = "",
    recruitment_info: str = "",
    recent_publications: list[str] | None = None,
    tags: list[str] | None = None,
    applicable_year: int | None = None,
    reputation: str = "",
    mentor_id: str | None = None,
) -> CuratedLink:
    """学生新增导师评价：仅保存学校/学院/导师/title/研究方向/联系方式/风评，提交后公开展示。

    新增评价时先匹配已收录导师：匹配成功则写入 `mentor_id` 并追加为该导师下一条风评；
    个人姓名类未匹配评价会自动补建最小导师总表记录并绑定（团队/方向/歧义仍保留在未匹配区）。
    返回的 link 附带 `_match_meta` 供路由组装响应。
    """

    school_clean = str(school or "").strip()[:128]
    college_clean = str(college or "").strip()[:128]
    teacher_clean = str(teacher or "").strip()[:128]
    title_clean = str(teacher_title or "").strip()[:64]
    direction_clean = str(direction or "").strip()[:512]
    contact_clean = str(public_contact or "").strip()[:512]
    profile_source_clean = str(profile_source or "").strip()[:512]
    summary_clean = str(summary or "").strip()[:500]
    lab_clean = str(lab or "").strip()[:200]
    recruitment_clean = str(recruitment_info or "").strip()[:1000]
    recent_clean = [str(item).strip()[:300] for item in (recent_publications or []) if str(item).strip()][:20]
    tag_clean = []
    for tag in tags or []:
        value = str(tag).strip()[:64]
        if value and value != "导师评价" and value not in tag_clean:
            tag_clean.append(value)
    reputation_clean = str(reputation or "").strip()[:MAX_REVIEW_TEXT_LENGTH]
    if not school_clean:
        raise AppError(422, "validation_error", "请填写学校")
    if not teacher_clean:
        raise AppError(422, "validation_error", "请填写导师姓名")
    if not reputation_clean:
        raise AppError(422, "validation_error", "请填写导师风评")
    from app.services import mentor_review_service

    match_meta = mentor_review_service.resolve_or_create_mentor_for_review(
        db,
        school=school_clean,
        teacher=teacher_clean,
        college=college_clean,
        requested_mentor_id=mentor_id,
        teacher_title=title_clean,
        direction=direction_clean,
        public_contact=contact_clean,
        profile_source=profile_source_clean,
        summary=summary_clean,
        lab=lab_clean,
        recruitment_info=recruitment_clean,
        recent_publications=recent_clean,
        tags=tag_clean,
        applicable_year=applicable_year,
    )
    resolved_mentor_id = match_meta.get("mentor_id")
    username = str(getattr(user, "username", "") or "student")[:40]
    display_title = (
        f"{school_clean}·{college_clean}·{teacher_clean}（导师评价）"
        if college_clean
        else f"{school_clean}·{teacher_clean}（导师评价）"
    )[:250]
    payload_review: dict[str, Any] = {"风评": reputation_clean}
    if title_clean:
        payload_review["title"] = title_clean
    if summary_clean:
        payload_review["summary"] = summary_clean
    if lab_clean:
        payload_review["lab"] = lab_clean
    if recruitment_clean:
        payload_review["recruitment_info"] = recruitment_clean
    if recent_clean:
        payload_review["recent_publications"] = recent_clean
    payload = {
        "title": display_title,
        "url": f"review:user:{uuid.uuid4().hex}",
        "source_name": "学生提交",
        "source_note": "学生个人经验分享，请自行判断并与官方信息核对。",
        "note": "",
        "tags": ["导师评价", *tag_clean][:20],
        "school": school_clean,
        "college": college_clean or None,
        "teacher": teacher_clean,
        "direction": direction_clean or None,
        "applicable_year": applicable_year,
        "updated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "credibility": "pending_verification",
        "access_status": "public",
        "display_status": "visible",
        "entry_kind": "teacher_review",
        "homepage_url": profile_source_clean or None,
        "public_contact": contact_clean or None,
        "review_payload": payload_review,
        "extra_fields": {},
        "mentor_id": resolved_mentor_id,
    }
    validated = validate_link_payload(payload, partial=False)
    link = CuratedLink(
        title=validated["title"],
        url=validated["url"],
        source_name=validated["source_name"],
        source_note=validated.get("source_note", ""),
        applicable_year=validated.get("applicable_year"),
        updated_date=validated.get("updated_date"),
        credibility=validated["credibility"],
        note=validated.get("note", ""),
        tags=validated.get("tags", []),
        access_status=validated["access_status"],
        display_status=validated["display_status"],
        school=validated.get("school"),
        college=validated.get("college"),
        teacher=validated.get("teacher"),
        direction=validated.get("direction"),
        degree=validated.get("degree"),
        extra_fields=validated.get("extra_fields", {}),
        entry_kind=validated["entry_kind"],
        builtin_key=None,
        homepage_url=validated.get("homepage_url"),
        public_contact=validated.get("public_contact"),
        manual_override=False,
        review_payload=validated.get("review_payload", {}),
        mentor_id=validated.get("mentor_id"),
        created_by=f"student:{username}"[:64],
        updated_by=f"student:{username}"[:64],
    )
    link._match_meta = match_meta  # type: ignore[attr-defined]
    db.add(link)
    db.flush()
    # 插入后按去重规则重新计算最终展示编号；若与已有风评内容完全相同则指向代表条目编号并标记合并
    if resolved_mentor_id:
        mapping = mentor_review_service.build_review_mapping(db)
        final_no = mapping.review_no_for_link(link.id)
        if final_no is None:
            final_no = mapping.review_no_for_reputation(resolved_mentor_id, reputation_clean)
            match_meta["merged_duplicate"] = True
        if final_no is not None:
            match_meta["review_no"] = final_no
        link._match_meta = match_meta  # type: ignore[attr-defined]
    return link


# ======================================================================================
# 私人评价链接导入与按批次软下架
# ======================================================================================

_PRIVATE_REVIEW_HEADER_ALIASES: dict[str, set[str]] = {
    "title": {"标题", "title"},
    "url": {"链接", "url", "网址"},
    "source_name": {"来源名称", "source_name", "来源"},
    "source_note": {"来源说明", "source_note"},
    "note": {"备注", "note"},
    "tags": {"标签", "tags"},
    "school": {"学校", "school"},
    "college": {"学院/单位", "学院", "单位", "college"},
    "teacher": {"导师/对象", "导师", "对象", "teacher"},
    "direction": {"方向/类别", "方向", "类别", "direction"},
    "degree": {"学位", "degree"},
    "applicable_year": {"适用年份", "年份", "applicable_year"},
    "updated_date": {"更新日期", "updated_date"},
    "credibility": {"可信度", "credibility"},
    "access_status": {"访问状态", "access_status"},
    "display_status": {"展示状态", "display_status"},
    "extra_fields": {"其他字段(JSON)", "其他字段（JSON）", "其他字段", "extra_fields"},
    "record_id": {"记录ID", "飞书记录ID", "飞书记录id", "record_id"},
    "source_url": {"来源链接", "source_url"},
    "entry_kind": {"评价类型", "类型", "entry_kind"},
    "public_contact": {"联系方式", "公开联系方式", "public_contact"},
    "teacher_title": {"title（人才帽子等）", "title(人才帽子等)", "职称", "职称/人才帽子", "人才帽子", "头衔", "teacher_title"},
    "reputation": {"风评", "reputation"},
    "com": {"强弱com", "强弱", "com"},
    "mentor_id": {"导师ID", "导师id", "mentor_id"},
}
_PRIVATE_ALIAS_LOOKUP = {
    re.sub(r"\s+", "", alias).lower(): field
    for field, aliases in _PRIVATE_REVIEW_HEADER_ALIASES.items() for alias in aliases
}


def _private_split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[,，、;；]", str(value or "")) if item.strip()]


def import_private_review_links(
    db: Session,
    *,
    filename: str,
    data: bytes,
    source_name: str = "导师评价导入",
    source_url: str = "",
    applicable_year: str = "",
    default_credibility: str = "pending_verification",
    mode: str = "upsert",
    actor_id: str | None = None,
    actor_username: str | None = None,
) -> dict[str, Any]:
    """导入私人评价链接 CSV/XLSX：必填标题/链接/来源名称，URL http/https 唯一，按 URL 幂等 upsert。"""

    import uuid

    if not filename:
        raise AppError(422, "missing_filename", "请选择要导入的 CSV 或 XLSX 文件")
    if mode not in {"upsert", "skip"}:
        raise AppError(422, "validation_error", "mode 仅支持 upsert 或 skip")
    if default_credibility not in VALID_CREDIBILITIES:
        raise AppError(422, "invalid_credibility", "可信度标记不合法")
    year_hint = None
    if str(applicable_year or "").strip():
        try:
            year_hint = int(applicable_year)
        except ValueError as exc:
            raise AppError(422, "invalid_year", "适用年份需为 2000-2100 的整数年份") from exc
        if not 2000 <= year_hint <= 2100:
            raise AppError(422, "invalid_year", "适用年份需为 2000-2100 的整数年份")
    rows = file_import_service._parse_import_file(filename, data)
    batch_id = str(uuid.uuid4())
    counts = {"created": 0, "updated": 0, "skipped": 0, "failed": 0}
    errors: list[dict[str, Any]] = []
    source_name_default = (str(source_name or "导师评价导入").strip() or "导师评价导入")[:120]
    for row in rows:
        mapped: dict[str, Any] = {}
        for key, value in row.fields.items():
            target = _PRIVATE_ALIAS_LOOKUP.get(re.sub(r"\s+", "", str(key)).lower())
            text = "" if value is None else str(value).strip()
            if target and text:
                mapped[target] = text
        raw_kind = str(mapped.get("entry_kind") or "").strip().lower()
        kind_map = {
            "导师评价": "teacher_review", "teacher_review": "teacher_review",
            "院校节奏": "department_com", "院校节奏评价": "department_com", "department_com": "department_com",
            "链接": "link", "link": "link", "": "link",
        }
        entry_kind = kind_map.get(raw_kind, "link")
        title = str(mapped.get("title") or "").strip()[:250]
        raw_url = str(mapped.get("url") or "").strip()
        row_source = (str(mapped.get("source_name") or "").strip() or source_name_default)[:120]
        school_value = str(mapped.get("school") or "").strip() or None
        college_value = str(mapped.get("college") or "").strip() or None
        teacher_value = str(mapped.get("teacher") or "").strip() or None
        if entry_kind == "teacher_review" and not title and school_value and teacher_value:
            title = (f"{school_value}·{college_value}·{teacher_value}（导师评价）" if college_value else f"{school_value}·{teacher_value}（导师评价）")[:250]
        if entry_kind == "department_com" and not title and school_value and college_value:
            title = f"{school_value}·{college_value}（强弱com）"[:250]
        missing = [name for name, value in (("标题", title), ("来源名称", row_source)) if not value]
        if entry_kind == "link":
            if not raw_url:
                missing.append("链接")
        else:
            if not school_value:
                missing.append("学校")
            if entry_kind == "teacher_review" and not (teacher_value or college_value):
                missing.append("导师或学院")
            if entry_kind == "department_com" and not college_value:
                missing.append("院系")
        if missing:
            counts["failed"] += 1
            if len(errors) < 50:
                errors.append({"row": row.row_number, "reason": f"缺少必填字段：{'、'.join(missing)}"})
            continue
        url = ""
        if entry_kind == "link":
            try:
                url = validate_external_url(raw_url, "url")
            except AppError:
                counts["failed"] += 1
                if len(errors) < 50:
                    errors.append({"row": row.row_number, "reason": "链接仅允许 http:// 或 https://"})
                continue
        elif raw_url and raw_url.startswith("review:"):
            url = raw_url[:512]
        else:
            import hashlib
            seed = "|".join([entry_kind, school_value or "", teacher_value or "", college_value or "", title])
            url = f"review:import:{hashlib.sha1(seed.encode('utf-8')).hexdigest()[:20]}"
        extra_fields: dict[str, Any] = {}
        raw_extra = str(mapped.get("extra_fields") or "").strip()
        if raw_extra:
            try:
                parsed = json.loads(raw_extra)
                if isinstance(parsed, dict):
                    extra_fields = {str(k)[:64]: v for k, v in parsed.items() if str(k) and not str(k).startswith("_")}
                else:
                    extra_fields = {"原始内容": raw_extra[:1000]}
            except ValueError:
                extra_fields = {"原始内容": raw_extra[:1000]}
        if mapped.get("record_id"):
            extra_fields.setdefault("记录ID", str(mapped["record_id"])[:128])
        year_value: int | None = year_hint
        if mapped.get("applicable_year"):
            try:
                year_value = int(mapped["applicable_year"])
            except ValueError:
                year_value = year_hint
            if year_value is not None and not 2000 <= year_value <= 2100:
                year_value = year_hint
        updated_date = str(mapped.get("updated_date") or "").strip() or None
        if year_value is None and not updated_date:
            counts["failed"] += 1
            if len(errors) < 50:
                errors.append({"row": row.row_number, "reason": "适用年份与更新日期至少填写一项"})
            continue
        review_payload: dict[str, Any] = {}
        if entry_kind == "teacher_review":
            teacher_title = str(mapped.get("teacher_title") or "").strip()[:64]
            reputation = str(mapped.get("reputation") or "").strip()[:MAX_REVIEW_TEXT_LENGTH]
            if teacher_title:
                review_payload["title"] = teacher_title
            if reputation:
                review_payload["风评"] = reputation
        elif entry_kind == "department_com":
            com_value = str(mapped.get("com") or "").strip()[:200]
            if com_value:
                review_payload["强弱com"] = com_value
        payload = {
            "title": title,
            "url": url,
            "source_name": row_source,
            "source_note": str(mapped.get("source_note") or "").strip()[:1000],
            "note": str(mapped.get("note") or "").strip()[:1000] if entry_kind == "link" else "",
            "tags": _private_split_list(mapped.get("tags")),
            "school": school_value,
            "college": college_value,
            "teacher": teacher_value,
            "direction": mapped.get("direction"),
            "degree": mapped.get("degree"),
            "teacher_title": mapped.get("teacher_title"),
            "applicable_year": year_value,
            "updated_date": updated_date,
            "credibility": mapped.get("credibility") or default_credibility,
            "access_status": mapped.get("access_status") or ("public" if entry_kind != "link" else "unverified"),
            "display_status": mapped.get("display_status") or "visible",
            "entry_kind": entry_kind,
            "homepage_url": None,
            "public_contact": mapped.get("public_contact"),
            "review_payload": review_payload,
            "extra_fields": extra_fields,
            "mentor_id": mapped.get("mentor_id"),
        }
        try:
            validated = validate_link_payload(payload, partial=False)
        except AppError as exc:
            counts["failed"] += 1
            if len(errors) < 50:
                errors.append({"row": row.row_number, "reason": exc.message})
            continue
        if entry_kind == "teacher_review":
            from app.services import mentor_review_service

            try:
                target = mentor_review_service.resolve_review_target(
                    db,
                    school=school_value or "",
                    teacher=teacher_value or "",
                    college=college_value or "",
                    requested_mentor_id=mapped.get("mentor_id"),
                )
            except AppError as exc:
                counts["failed"] += 1
                if len(errors) < 50:
                    errors.append({"row": row.row_number, "reason": exc.message})
                continue
            validated["mentor_id"] = target.get("mentor_id")
        existing = db.scalar(select(CuratedLink).where(CuratedLink.url == validated["url"]))
        if existing is not None and mode == "skip":
            counts["skipped"] += 1
            continue
        if existing is not None and existing.created_by != "import":
            counts["skipped"] += 1
            if len(errors) < 50:
                errors.append({"row": row.row_number, "reason": "该 URL 已由管理员维护，已跳过"})
            continue
        if existing is None:
            link = CuratedLink(
                title=validated["title"],
                url=validated["url"],
                source_name=validated["source_name"],
                source_note=validated.get("source_note", ""),
                applicable_year=validated.get("applicable_year"),
                updated_date=validated.get("updated_date"),
                credibility=validated["credibility"],
                note=validated.get("note", ""),
                tags=validated.get("tags", []),
                access_status=validated["access_status"],
                display_status=validated["display_status"],
                school=validated.get("school"),
                college=validated.get("college"),
                teacher=validated.get("teacher"),
                direction=validated.get("direction"),
                degree=validated.get("degree"),
                extra_fields=validated.get("extra_fields", {}),
                entry_kind=validated.get("entry_kind", "link"),
                homepage_url=validated.get("homepage_url"),
                public_contact=validated.get("public_contact"),
                review_payload=validated.get("review_payload", {}),
                mentor_id=validated.get("mentor_id"),
                import_batch_id=batch_id,
                created_by="import",
                updated_by=actor_username or "import",
            )
            db.add(link)
            counts["created"] += 1
        else:
            for key in (
                "title", "source_name", "source_note", "applicable_year", "updated_date",
                "credibility", "note", "tags", "access_status", "display_status",
                "school", "college", "teacher", "direction", "degree", "extra_fields",
                "entry_kind", "homepage_url", "public_contact", "review_payload", "mentor_id",
            ):
                setattr(existing, key, validated.get(key))
            existing.import_batch_id = batch_id
            existing.updated_by = actor_username or "import"
            existing.updated_at = utcnow()
            counts["updated"] += 1
    db.flush()
    from app.services import audit_service

    audit_service.write_audit(
        db,
        audit_service.ACTION_PRIVATE_REVIEW_LINK_IMPORT,
        actor_type="admin",
        actor_id=actor_id,
        actor_username=actor_username,
        detail={"filename": filename[:128], "counts": counts, "batch_id": batch_id, "mode": mode},
    )
    db.commit()
    return {
        "created": counts["created"],
        "updated": counts["updated"],
        "skipped": counts["skipped"],
        "failed": counts["failed"],
        "errors": errors,
        "batch_id": batch_id,
    }


def offline_import_batch(db: Session, batch_id: str, *, offline: bool = True, actor_username: str | None = None) -> int:
    """按导入批次软下架/恢复私人评价链接。"""

    rows = list(
        db.scalars(
            select(CuratedLink).where(CuratedLink.import_batch_id == batch_id, CuratedLink.created_by == "import")
        ).all()
    )
    for row in rows:
        row.display_status = "offline" if offline else "visible"
        row.updated_by = actor_username or "admin"
        row.updated_at = utcnow()
    db.flush()
    return len(rows)


# ======================================================================================
# 旧公开精选链接重分类迁移（110 条按规则分流）
# ======================================================================================

_GENERAL_ENTRY_TITLES = ("中国研究生招生信息网", "研招网", "软科中国大学排名")
_RECV_PATTERN = re.compile(r"(接收|招收)[^。；]{0,14}(推免|推荐免试|免试攻读)|接收优秀应届|推免生接收")
_TRANSFER_PATTERN = re.compile(r"推荐免试|推免|保研")


def _legacy_snapshot_path() -> Path:
    settings = get_settings()
    requested = Path(settings.curated_links_file).expanduser()
    if not requested.is_absolute():
        candidates = [Path.cwd() / requested, Path(__file__).resolve().parents[3] / requested]
        resolved = next((item for item in candidates if item.is_file()), None)
        if resolved is not None:
            return resolved
    return requested


def classify_legacy_link(item: dict[str, Any]) -> dict[str, Any]:
    """按既定优先级对一条旧公开精选链接分类，返回判定与原因。"""

    title = str(item.get("title") or "")
    source_name = str(item.get("source_name") or "")
    source_note = str(item.get("source_note") or "")
    tags = [str(tag) for tag in (item.get("tags") or [])]
    url = str(item.get("url") or "")
    host = (urlsplit(url).hostname or "").lower()
    text = " ".join([title, source_name, source_note, " ".join(tags)])
    if host == "suda.edu.cn" or host.endswith(".suda.edu.cn") or "苏州大学" in text or "苏大" in text:
        return {"decision": "suda_policy", "target": "苏大政策咨询", "reason": "苏州大学相关链接优先归入苏大政策咨询"}
    if "接收推免政策" in tags or _RECV_PATTERN.search(text) or (
        "院校推免政策" in tags and _TRANSFER_PATTERN.search(title)
    ):
        return {"decision": "knowledge", "target": "知识库中心", "reason": "非苏大接收/招收推免链接并入知识库"}
    if any(marker in title for marker in _GENERAL_ENTRY_TITLES):
        return {"decision": "general", "target": "知识库中心通用链接", "reason": "非苏大、非推荐免试通用入口归入知识库"}
    if _TRANSFER_PATTERN.search(text) or host in {"chsi.com.cn", "www.chsi.com.cn"}:
        return {"decision": "delete", "target": "下架删除（保留备份）", "reason": "非苏大其余推荐免试公开链接按规则下架"}
    return {"decision": "unclassified", "target": "未分类（保留待人工确认）", "reason": "未命中重分类规则，不自动删除"}


def _extract_school_for_link(item: dict[str, Any]) -> str | None:
    for tag in item.get("tags") or []:
        text = str(tag)
        if text.endswith("大学") and not text.startswith("苏州"):
            return text[:128]
    title = str(item.get("title") or "")
    match = re.search(r"([一-龥]{2,12}大学)", title)
    if match:
        return match.group(1)[:128]
    return None


def _extract_college_for_link(item: dict[str, Any]) -> str | None:
    for tag in item.get("tags") or []:
        text = str(tag)
        if any(text.endswith(suffix) for suffix in ("学院", "学部", "研究生院", "教务处")):
            if len(text) <= 32:
                return text[:128]
    return None


def reclassify_legacy_links(db: Session, *, apply: bool = False, overrides: dict[str, str] | None = None) -> dict[str, Any]:
    """对旧公开精选链接按规则重分类；`apply=False` 仅输出逐条报告，`apply=True` 单事务迁移并写备份。"""

    import json as _json

    overrides = overrides or {}
    legacy_urls: set[str] = set()
    snapshot = _legacy_snapshot_path()
    if snapshot.is_file():
        try:
            raw_legacy = _json.loads(snapshot.read_text(encoding="utf-8"))
            legacy_items = raw_legacy.get("links") or raw_legacy.get("items") or [] if isinstance(raw_legacy, dict) else raw_legacy
            if isinstance(legacy_items, list):
                legacy_urls = {str(item.get("url") or "").strip() for item in legacy_items if isinstance(item, dict)}
        except (OSError, ValueError):
            legacy_urls = set()
    all_seed_rows = list(
        db.scalars(
            select(CuratedLink).where(CuratedLink.created_by == "seed").order_by(CuratedLink.created_at.asc())
        ).all()
    )
    db_rows = [row for row in all_seed_rows if not legacy_urls or row.url in legacy_urls]
    source_items: list[dict[str, Any]] = []
    row_by_url: dict[str, CuratedLink] = {}
    if db_rows:
        for row in db_rows:
            row_by_url[row.url] = row
            source_items.append({
                "id": row.id,
                "title": row.title,
                "url": row.url,
                "source_name": row.source_name,
                "source_note": row.source_note,
                "applicable_year": row.applicable_year,
                "updated_date": row.updated_date,
                "credibility": row.credibility,
                "note": row.note,
                "tags": row.tags or [],
                "access_status": row.access_status,
                "display_status": row.display_status,
                "created_by": row.created_by,
            })
    else:
        snapshot = _legacy_snapshot_path()
        if snapshot.is_file():
            try:
                raw = _json.loads(snapshot.read_text(encoding="utf-8"))
                items = raw.get("links") or raw.get("items") or [] if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            source_items.append(item)
            except (OSError, ValueError):
                source_items = []
    counts = {
        "suda_policy": 0, "knowledge": 0, "delete": 0, "general": 0, "unclassified": 0,
    }
    items_report: list[dict[str, Any]] = []
    changes = 0
    entries_created = 0
    entries_skipped = 0
    offline_links = 0
    now = utcnow()
    backup_rows: list[dict[str, Any]] = []

    def _entry_exists(external_id: str, entry_type: str) -> bool:
        return db.scalar(
            select(KnowledgeEntry.id).where(
                KnowledgeEntry.external_id == external_id,
                KnowledgeEntry.entry_type == entry_type,
            )
        ) is not None

    for item in source_items:
        url = str(item.get("url") or "").strip()
        decision = overrides.get(url) or overrides.get(str(item.get("title") or ""))
        if decision:
            classification = {"decision": decision, "target": decision, "reason": "人工豁免规则"}
        else:
            classification = classify_legacy_link(item)
        counts[classification["decision"]] = counts.get(classification["decision"], 0) + 1
        row = row_by_url.get(url)
        link_identity = row.id if row is not None else "snap-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        external_id = f"legacy-curated:{link_identity}"
        report_item = {
            "link_id": row.id if row is not None else None,
            "title": str(item.get("title") or ""),
            "url": url,
            "source_name": str(item.get("source_name") or ""),
            "decision": classification["decision"],
            "target": classification["target"],
            "reason": classification["reason"],
        }
        items_report.append(report_item)
        if not apply:
            continue
        if row is not None:
            backup_rows.append({
                "id": row.id, "title": row.title, "url": row.url,
                "display_status": row.display_status, "note": row.note,
                "updated_by": row.updated_by,
            })
        if classification["decision"] in {"suda_policy", "knowledge", "general"}:
            entry_type = {
                "suda_policy": "suda_policy_link",
                "knowledge": "policy_link",
                "general": "general_link",
            }[classification["decision"]]
            if _entry_exists(external_id, entry_type):
                entries_skipped += 1
            else:
                tags = [str(tag) for tag in (item.get("tags") or [])]
                if classification["decision"] == "knowledge" and "院校接收推免链接" not in tags:
                    tags.append("院校接收推免链接")
                if classification["decision"] == "suda_policy" and "苏大政策咨询" not in tags:
                    tags.append("苏大政策咨询")
                entry = KnowledgeEntry(
                    source_id=None,
                    external_id=external_id,
                    entry_type=entry_type,
                    title=str(item.get("title") or "未命名链接")[:256],
                    summary=str(item.get("source_note") or "")[:2000] or None,
                    content=None,
                    school="苏州大学" if classification["decision"] == "suda_policy" else _extract_school_for_link(item),
                    college=_extract_college_for_link(item) if classification["decision"] == "suda_policy" else None,
                    teacher=None,
                    research_directions=[],
                    assessment_result=None,
                    contact_info=None,
                    notes=None,
                    reputation=None,
                    discovery_channel="旧精选链接迁移",
                    extra_fields={
                        "legacy_source_note": str(item.get("source_note") or "")[:1000],
                        "legacy_note": str(item.get("note") or "")[:1000],
                        "legacy_updated_date": item.get("updated_date"),
                        "source_batch": "legacy_curated_links",
                    },
                    missing_fields=[],
                    source_url=safe_public_url(url),
                    source_name=str(item.get("source_name") or "")[:128] or None,
                    applicable_year=item.get("applicable_year"),
                    source_updated_at=str(item.get("updated_date") or "")[:64] or None,
                    fetched_at=now,
                    credibility=str(item.get("credibility") or "pending_verification"),
                    confidence_note="由旧公开精选链接按既定规则重分类迁移，未新增或编造条款与年份",
                    tags=tags,
                    display_status="visible",
                )
                db.add(entry)
                entries_created += 1
                changes += 1
        if row is not None and row.display_status != "offline":
            row.display_status = "offline"
            row.updated_by = "migration:curated_reclassify"
            row.updated_at = now
            existing_note = row.note or ""
            migration_note = f"已按旧精选链接重分类规则迁移：{classification['target']}"
            if migration_note not in existing_note:
                row.note = (existing_note + "；" + migration_note).strip("；")[:1000]
            offline_links += 1
            changes += 1
    backup_path: str | None = None
    if apply:
        report = {
            "generated_at": now.isoformat(),
            "applied": True,
            "total": len(source_items),
            "counts": counts,
            "entries_created": entries_created,
            "entries_skipped": entries_skipped,
            "offline_links": offline_links,
            "items": items_report,
            "backup_rows": backup_rows,
        }
        if changes > 0:
            try:
                settings = get_settings()
                backup_dir = Path(settings.knowledge_dir).expanduser().resolve().parent / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = now.strftime("%Y%m%d%H%M%S")
                backup_file = backup_dir / f"curated_links_migration_{stamp}.json"
                backup_file.write_text(_json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                backup_path = str(backup_file)
            except OSError:
                backup_path = None
            db.commit()
        else:
            db.rollback()
        report["backup_path"] = backup_path
        return report
    return {
        "generated_at": now.isoformat(),
        "applied": False,
        "total": len(source_items),
        "counts": counts,
        "entries_created": 0,
        "entries_skipped": 0,
        "offline_links": 0,
        "items": items_report,
        "backup_path": None,
    }
