"""导师表一次性导入与合并不删除既有条目的服务。"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import ImportedMentor, utcnow
from app.db.session import get_current_database_url, get_data_revision
from app.knowledge.loader import KnowledgeLoader, get_loader
from app.knowledge.mentor_title import clean_mentor_title
from app.knowledge.models import MentorItem
from app.knowledge.retrievers import (
    CREDIBILITY_PRIORITY,
    _normalize,
    score_mentor_fields,
    search_mentors as loader_search_mentors,
    tokenize_mentor_query,
)
from app.services import audit_service, contact_service, file_import_service
from app.services.credibility import CREDIBILITY_LABELS, VALID_CREDIBILITIES
from app.services.perf_cache import MISS, BoundedLRUCache, SingleFlight, cache_enabled

MENTOR_DATA_FIELDS: tuple[str, ...] = (
    "name", "school", "college", "title", "research_interests", "lab",
    "recent_publications", "public_contact", "recruitment_info", "profile_source",
    "summary", "notes", "direction", "homepage_status", "homepage_source",
    "homepage_note", "record_origin", "missing_fields", "tags",
)
_MENTOR_LIST_FIELDS = ("research_interests", "recent_publications", "missing_fields", "tags")
_MENTOR_STRING_FIELDS = (
    "college", "title", "lab", "public_contact", "recruitment_info", "profile_source",
    "summary", "notes", "direction", "homepage_status", "homepage_source", "homepage_note",
)

# 仅识别明确公开的列；私人联系方式列不进入公开字段
_HEADER_ALIASES: dict[str, set[str]] = {
    "name": {"姓名", "导师姓名", "name"},
    "school": {"学校", "院校", "所在学校", "school"},
    "college": {"学院", "院系", "所在学院", "college"},
    "title": {"职称", "职位", "title"},
    "research_interests": {"研究方向", "研究兴趣", "research_interests"},
    "lab": {"课题组/实验室", "课题组", "实验室", "lab"},
    "recent_publications": {"近期论文", "近期论文/成果", "论文", "recent_publications"},
    "public_contact": {"公开联系方式", "公开邮箱", "公开联系邮箱", "public_contact"},
    "recruitment_info": {"招生信息", "招生说明", "recruitment_info"},
    "profile_source": {"个人主页", "主页", "profile_source"},
    "notes": {"备注", "说明", "notes"},
    "extra_fields": {"其他字段(JSON)", "其他字段（JSON）", "其他字段", "extra_fields"},
    "record_id": {"飞书记录ID", "飞书记录id", "记录ID", "record_id"},
    "source_name": {"来源名称", "source_name"},
    "source_url": {"来源链接", "source_url"},
    "applicable_year": {"适用年份", "年份", "applicable_year"},
    "updated_at": {"更新时间", "updated_at"},
    "missing_fields": {"缺失字段", "missing_fields"},
    "summary": {"summary", "摘要", "简单摘要", "个人简介摘要"},
    "homepage_status": {"homepage_status", "主页状态"},
    "homepage_source": {"homepage_source", "主页来源"},
    "homepage_note": {"homepage_note", "主页说明"},
    "credibility": {"credibility", "可信度"},
    "confidence_note": {"confidence_note", "可信度说明", "核验说明"},
    "source_collected_at": {"source_collected_at", "采集日期"},
    "tags": {"tags", "标签"},
}
_PRIVATE_CONTACT_RE = re.compile(r"(私人|私下|手机|电话|微信|wechat|qq|邮箱|email|联系方式|contact)", re.IGNORECASE)


def _norm_header(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").strip().lower())


_ALIAS_LOOKUP: dict[str, str] = {
    _norm_header(alias): field for field, aliases in _HEADER_ALIASES.items() for alias in aliases
}


def _split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[,，、;；]", str(value or "")) if item.strip()]


def _parse_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    return {"原始内容": text[:1000]}


def _map_row(fields: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    mapped: dict[str, Any] = {}
    unknown: dict[str, str] = {}
    for key, value in fields.items():
        target = _ALIAS_LOOKUP.get(_norm_header(key))
        text = "" if value is None else str(value).strip()
        if target:
            if text:
                mapped[target] = text
            continue
        if not text:
            continue
        if key.startswith("_") or _PRIVATE_CONTACT_RE.search(key):
            # 未识别的联系方式/私密列不公开，仅保留在隐藏字段
            mapped.setdefault("_private_fields", {})[key] = text
            continue
        unknown[key] = text[:1000]
    if unknown:
        if mapped.get("extra_fields"):
            extra = _parse_json_object(mapped["extra_fields"])
            for k, v in unknown.items():
                extra.setdefault(k, v)
            mapped["extra_fields"] = json.dumps(extra, ensure_ascii=False)
        else:
            mapped["extra_fields"] = json.dumps(unknown, ensure_ascii=False)
    return mapped, unknown


def _safe_extra(raw: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if str(key).startswith("_") or _PRIVATE_CONTACT_RE.search(str(key)):
            continue
        if isinstance(value, (str, int, float, bool)):
            result[str(key)[:64]] = contact_service.mask_text(str(value))[:1000] if isinstance(value, str) else value
    return result


def import_mentors_file(
    db: Session,
    *,
    filename: str,
    data: bytes,
    source_name: str = "导师表导入",
    source_url: str = "",
    applicable_year: str = "",
    default_credibility: str = "pending_verification",
    mode: str = "upsert",
    actor_id: str | None = None,
    actor_username: str | None = None,
) -> dict[str, Any]:
    """导入 CSV/XLSX 导师表：缺姓名/学校行跳过并记录，重复导入按来源+记录ID幂等 upsert。"""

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
    if len(rows) > file_import_service.MAX_IMPORT_ROWS:
        raise AppError(422, "too_many_rows", f"单次最多导入 {file_import_service.MAX_IMPORT_ROWS} 行数据")
    source_name_clean = (str(source_name or "导师表导入").strip() or "导师表导入")[:120]
    source_url_clean = contact_service.mask_text(str(source_url or "").strip())[:500] if source_url else ""
    batch_id = str(uuid.uuid4())
    counts = {"created": 0, "updated": 0, "skipped": 0, "failed": 0}
    errors: list[dict[str, Any]] = []
    now = utcnow()

    for row in rows:
        mapped, _unknown = _map_row(row.fields)
        name = str(mapped.get("name") or "").strip()[:128]
        school = str(mapped.get("school") or "").strip()[:128]
        row_source = (str(mapped.get("source_name") or "").strip() or source_name_clean)[:120]
        if not name or not school:
            counts["failed"] += 1
            if len(errors) < 50:
                missing = [label for label, value in (("姓名", name), ("学校", school)) if not value]
                errors.append({"row": row.row_number, "reason": f"缺少必填字段：{'、'.join(missing)}"})
            continue
        profile_source = contact_service.mask_text(str(mapped.get("profile_source") or "").strip())[:512] or None
        external_id = (str(mapped.get("record_id") or "").strip() or "sha1:" + hashlib.sha1(
            f"{school}|{mapped.get('college') or ''}|{name}|{profile_source or ''}".encode("utf-8")
        ).hexdigest()[:32])[:128]
        existing = db.scalar(
            select(ImportedMentor).where(
                ImportedMentor.source_name == row_source,
                ImportedMentor.external_id == external_id,
            )
        )
        if existing is not None and mode == "skip":
            counts["skipped"] += 1
            continue
        jobj = _parse_json_object(mapped.get("extra_fields"))
        private_fields = mapped.get("_private_fields") if isinstance(mapped.get("_private_fields"), dict) else {}
        extra_fields = _safe_extra(jobj)
        if private_fields:
            extra_fields["_private_fields"] = {k: contact_service.mask_text(str(v))[:500] for k, v in private_fields.items()}
        for extra_key in ("homepage_status", "homepage_source", "homepage_note"):
            if mapped.get(extra_key):
                extra_fields[extra_key] = str(mapped[extra_key]).strip()[:512]
        row_credibility = str(mapped.get("credibility") or "").strip() or default_credibility
        if row_credibility not in VALID_CREDIBILITIES:
            row_credibility = default_credibility
        interests = _split_list(mapped.get("research_interests"))
        publications = _split_list(mapped.get("recent_publications"))
        row_year = None
        try:
            if mapped.get("applicable_year"):
                parsed_year = int(mapped["applicable_year"])
                if 2000 <= parsed_year <= 2100:
                    row_year = parsed_year
        except ValueError:
            row_year = None
        row_year = row_year or year_hint
        public_contact = str(mapped.get("public_contact") or "").strip()[:500] or None
        values = {
            "name": name,
            "school": school,
            "college": (str(mapped.get("college") or "").strip()[:128] or None),
            "title": clean_mentor_title(str(mapped.get("title") or "").strip(), school=school, name=name),
            "research_interests": interests,
            "lab": (str(mapped.get("lab") or "").strip()[:256] or None),
            "recent_publications": publications,
            "public_contact": public_contact,
            "recruitment_info": (contact_service.mask_text(str(mapped.get("recruitment_info") or "").strip())[:2000] or None),
            "profile_source": profile_source,
            "summary": (contact_service.mask_text(str(mapped.get("summary") or "").strip())[:2000] or None),
            "notes": (contact_service.mask_text(str(mapped.get("notes") or "").strip())[:2000] or None),
            "extra_fields": extra_fields,
            "missing_fields": [key for key, value in (
                ("college", mapped.get("college")), ("research_interests", interests),
                ("public_contact", public_contact), ("recruitment_info", mapped.get("recruitment_info")),
                ("profile_source", profile_source),
            ) if not value],
            "source_url": contact_service.mask_text(str(mapped.get("source_url") or source_url_clean).strip())[:512] or None,
            "source_url_label": row_source,
            "applicable_year": row_year,
            "credibility": row_credibility,
            "confidence_note": (contact_service.mask_text(str(mapped.get("confidence_note") or "").strip())[:1000] or f"由「{row_source}」导入，未逐条人工核验"),
            "tags": _split_list(mapped.get("tags"))[:12] or ["导入导师"],
            "import_batch_id": batch_id,
            "display_status": "visible",
            "updated_at": now,
        }
        if existing is None:
            row_obj = ImportedMentor(
                source_name=row_source,
                external_id=external_id,
                created_at=now,
                **values,
            )
            db.add(row_obj)
            counts["created"] += 1
        else:
            for key, value in values.items():
                setattr(existing, key, value)
            existing.deleted_at = None
            counts["updated"] += 1
    db.flush()
    audit_service.write_audit(
        db,
        audit_service.ACTION_MENTOR_IMPORT,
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


def _imported_origin(row: ImportedMentor) -> str:
    extra = row.extra_fields if isinstance(row.extra_fields, dict) else {}
    origin = str(extra.get("record_origin") or "").strip()
    if origin:
        return origin
    if str(row.source_name or "").startswith("学生评价补充") or str(row.external_id or "").startswith("review:"):
        return "student_review"
    return "imported"


def _imported_wrapped(row: ImportedMentor) -> dict[str, Any]:
    source_url = row.source_url or row.profile_source
    extra = row.extra_fields if isinstance(row.extra_fields, dict) else {}
    origin = _imported_origin(row)
    title = clean_mentor_title(row.title, school=row.school, name=row.name)
    return {
        "id": row.id,
        "title": title or row.name,
        "category": "mentor",
        "credibility": row.credibility,
        "credibility_label": CREDIBILITY_LABELS.get(row.credibility, "【待核验】"),
        "credibility_note": row.confidence_note,
        "applicable_year": row.applicable_year,
        "source": {"name": row.source_name, "url": source_url},
        "confidence_note": row.confidence_note,
        "record_origin": origin,
        "tags": list(row.tags or []),
        "data": {
            "name": row.name,
            "school": row.school,
            "college": row.college,
            "title": title,
            "research_interests": list(row.research_interests or []),
            "lab": row.lab,
            "recent_publications": list(row.recent_publications or []),
            "public_contact": row.public_contact,
            "recruitment_info": row.recruitment_info,
            "profile_source": row.profile_source or row.source_url,
            "summary": row.summary,
            "notes": row.notes,
            "direction": extra.get("direction"),
            "homepage_status": extra.get("homepage_status"),
            "homepage_source": extra.get("homepage_source"),
            "homepage_note": extra.get("homepage_note"),
            "record_origin": origin,
            "missing_fields": list(row.missing_fields or []),
        },
    }


def serialize_mentor_item(
    wrapped: dict[str, Any],
    mapping: Any = None,
    *,
    include_reviews: bool = False,
) -> dict[str, Any]:
    """统一导师序列化：固定可空字段键集合、清洗占位 Title、补充去重后风评计数。"""

    item = dict(wrapped)
    mentor_id = str(wrapped.get("id") or "")
    data = dict(wrapped.get("data") or {})
    if mapping is not None and mentor_id:
        filled = mapping.fill_for(mentor_id)
        for field in MENTOR_DATA_FIELDS:
            incoming = filled.get(field)
            if not incoming:
                continue
            if not data.get(field):
                data[field] = incoming
            elif field == "homepage_status" and data.get(field) == "missing":
                data[field] = incoming
            elif field == "homepage_source" and data.get(field) in (None, "", "未找到（待补充）"):
                data[field] = incoming
    school = data.get("school") or ""
    name = data.get("name") or ""
    for field in _MENTOR_STRING_FIELDS:
        value = data.get(field)
        data[field] = str(value).strip() if value not in (None, "") and str(value).strip() else None
    data["name"] = str(name).strip()
    data["school"] = str(school).strip()
    data["title"] = clean_mentor_title(data.get("title"), school=data.get("school"), name=data.get("name"))
    for field in _MENTOR_LIST_FIELDS:
        value = data.get(field)
        data[field] = list(value) if isinstance(value, (list, tuple)) else []
    origin = data.get("record_origin") or wrapped.get("record_origin") or "static"
    if origin not in {"static", "imported", "sync", "student_review", "site_collection"}:
        origin = "static"
    data["record_origin"] = origin
    data.setdefault("profile_source", None)
    item["data"] = data
    if not item.get("tags") and data.get("tags"):
        item["tags"] = data["tags"]
    item["mentor_id"] = mentor_id
    item["record_origin"] = origin
    if item.get("title"):
        cleaned_top = clean_mentor_title(item.get("title"), school=data.get("school"), name=data.get("name"))
        item["title"] = cleaned_top or data.get("name") or ""
    else:
        item["title"] = data.get("name") or ""
    if not item.get("source") or not isinstance(item.get("source"), dict):
        item["source"] = {"name": "导师公开信息", "url": data.get("profile_source")}
    elif not item["source"].get("name"):
        item["source"] = {**item["source"], "name": "导师公开信息"}
    if mapping is not None and mentor_id:
        review_count = mapping.review_count_for(mentor_id)
        item["review_count"] = review_count
        if include_reviews:
            item["reviews"] = mapping.reviews_for(mentor_id)
            item["match_status"] = "matched"
    else:
        item.setdefault("review_count", 0)
    return item


def _natural_key(data: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(data.get("school") or "").strip().lower(),
        str(data.get("college") or "").strip().lower(),
        str(data.get("name") or "").strip().lower(),
    )


def _fill_missing_mentor_fields(target: dict[str, Any], source: dict[str, Any]) -> None:
    """仅用 source 的非空字段补齐 target 空缺字段，不覆盖已有值。"""

    for field in _MENTOR_STRING_FIELDS:
        if not target.get(field) and source.get(field):
            target[field] = source[field]
    for field in _MENTOR_LIST_FIELDS:
        if not target.get(field) and source.get(field):
            target[field] = list(source[field])


_STATIC_WRAP_CACHE = BoundedLRUCache(max_entries=8, max_bytes=16 * 1024 * 1024)
_MERGED_ENTRY_CACHE = BoundedLRUCache(max_entries=16, max_bytes=64 * 1024 * 1024)
_STATIC_SINGLEFLIGHT = SingleFlight()
_MERGED_SINGLEFLIGHT = SingleFlight()


def _static_mentor_entries(loader: KnowledgeLoader) -> list[dict[str, Any]]:
    """静态导师包装条目按 `(loader 实例, 快照版本)` 缓存，避免每次请求重复 Pydantic 序列化。"""

    cache_key = (id(loader), loader.snapshot_version)
    if cache_enabled():
        cached = _STATIC_WRAP_CACHE.get(cache_key)
        if cached is not MISS:
            return cached

    def _build() -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for item in loader.datasets.get("mentors") or []:
            if not isinstance(item, MentorItem):
                continue
            wrapped = loader.wrap(item, "mentor")
            wrapped["record_origin"] = "static"
            data = wrapped.setdefault("data", {})
            data.setdefault("record_origin", "static")
            entries.append(wrapped)
        if cache_enabled():
            _STATIC_WRAP_CACHE.set(cache_key, entries, size=len(entries) * 1024, ttl=None)
        return entries

    return _STATIC_SINGLEFLIGHT.run(("static_mentors", cache_key), _build)


def merged_mentor_entries(db: Session, loader: KnowledgeLoader | None = None) -> list[dict[str, Any]]:
    """合并读取既有静态导师与已导入导师：静态为基准、空字段由导入补齐，不删除任何既有条目。

    静态条目与导入条目统一按自然键 ``(school, college, name)`` 去重；重复导入记录只补空，
    不重复追加到总表。结果按数据版本与知识快照版本缓存，写操作提交/刷新后立即失效。
    """

    loader = loader or get_loader()
    db_url = get_current_database_url()
    cache_key = (db_url, get_data_revision(), id(loader), loader.snapshot_version)
    if cache_enabled():
        cached = _MERGED_ENTRY_CACHE.get(cache_key)
        if cached is not MISS:
            return cached

    def _build() -> list[dict[str, Any]]:
        static_entries = _static_mentor_entries(loader)
        imported_rows: list[ImportedMentor] = []
        if db is not None:
            try:
                imported_rows = list(
                    db.scalars(
                        select(ImportedMentor)
                        .where(ImportedMentor.display_status == "visible", ImportedMentor.deleted_at.is_(None))
                        .order_by(ImportedMentor.updated_at.desc())
                    ).all()
                )
            except Exception:  # noqa: BLE001
                imported_rows = []
        by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
        deduped_static: list[dict[str, Any]] = []
        for cached_wrapped in static_entries:
            # 复制外层与 data 字典，避免合并补空污染共享静态缓存
            wrapped = dict(cached_wrapped)
            wrapped["data"] = dict(cached_wrapped.get("data") or {})
            wrapped["record_origin"] = "static"
            wrapped["data"].setdefault("record_origin", "static")
            data = wrapped["data"]
            key = _natural_key(data)
            existing = by_key.get(key)
            if existing is not None:
                _fill_missing_mentor_fields(existing["data"], data)
                continue
            by_key[key] = wrapped
            deduped_static.append(wrapped)
        for row in imported_rows:
            wrapped = _imported_wrapped(row)
            key = _natural_key(wrapped["data"])
            existing = by_key.get(key)
            if existing is not None:
                _fill_missing_mentor_fields(existing["data"], wrapped["data"])
                continue
            by_key[key] = wrapped
            deduped_static.append(wrapped)
        if cache_enabled():
            _MERGED_ENTRY_CACHE.set(cache_key, deduped_static, size=len(deduped_static) * 1536, ttl=None)
        return deduped_static

    return _MERGED_SINGLEFLIGHT.run(("merged_mentors", cache_key), _build)


def _updated_sort_rank(wrapped: dict[str, Any]) -> int:
    """按 updated_at 倒序的稳定排序辅助值：缺失日期排在最后。"""

    raw = str(wrapped.get("updated_at") or "")
    digits = re.sub(r"\D", "", raw[:10])
    if len(digits) >= 8:
        try:
            return -int(digits[:8])
        except ValueError:
            return 0
    return 0


def search_mentors_merged(
    db: Session,
    *,
    school: str | None = None,
    college: str | None = None,
    research_interests: list[str] | None = None,
    q: str | None = None,
    mentor_id: str | None = None,
    limit: int | None = 20,
    loader: KnowledgeLoader | None = None,
    mapping: Any = None,
    include_review_text: bool = False,
) -> list[tuple[dict[str, Any], float]]:
    """在合并导师集合上执行导师专用分词、字段加权打分与稳定排序。

    可选传入 ``mapping``（评价归并结果）并在 ``include_review_text=True`` 时把去重后风评正文纳入匹配；
    评价命中与导师字段命中在统一排序中竞争，不再以 0 分追加到列表尾部。
    """

    entries = merged_mentor_entries(db, loader)
    tokens = tokenize_mentor_query(q)
    has_query = bool(tokens or research_interests)
    school_norm = _normalize(school)
    college_norm = _normalize(college)
    scored: list[tuple[dict[str, Any], float, bool]] = []
    for wrapped in entries:
        data = wrapped.get("data") or {}
        if mentor_id and wrapped.get("id") != mentor_id:
            continue
        if school_norm and school_norm not in _normalize(data.get("school")):
            continue
        if college_norm and college_norm not in _normalize(data.get("college")):
            continue
        if not has_query:
            # 无关键词与研究兴趣条件时不计算字段打分（既有打分结果恒为 0），直接保留稳定顺序
            scored.append((wrapped, 0.0, False))
            continue
        review_texts: list[str] | None = None
        if include_review_text and mapping is not None and tokens:
            review_texts = [
                str(review.get("reputation") or "")
                for review in mapping.reviews_for(str(wrapped.get("id") or ""))
            ]
        score, name_exact = score_mentor_fields(
            data,
            wrapped,
            tokens,
            q or "",
            research_interests=research_interests,
            review_texts=review_texts,
        )
        if score <= 0:
            continue
        scored.append((wrapped, score, name_exact))
    if tokens or research_interests:
        scored.sort(
            key=lambda entry: (
                -entry[1],
                -int(entry[2]),
                CREDIBILITY_PRIORITY.get(entry[0].get("credibility"), 99),
                _updated_sort_rank(entry[0]),
                str(entry[0].get("id") or ""),
            )
        )
    else:
        # 无关键词时保持既有稳定顺序与可信度优先级，避免翻页结果漂移
        scored.sort(key=lambda entry: (-entry[1], CREDIBILITY_PRIORITY.get(entry[0].get("credibility"), 99)))
    selected = scored if limit is None else scored[:limit]
    return [(wrapped, score) for wrapped, score, _name_exact in selected]


def offline_import_batch(db: Session, batch_id: str, *, offline: bool = True) -> int:
    """按导入批次软下架/恢复导师记录，可回滚。"""

    rows = list(db.scalars(select(ImportedMentor).where(ImportedMentor.import_batch_id == batch_id)).all())
    for row in rows:
        row.display_status = "offline" if offline else "visible"
        row.deleted_at = utcnow() if offline else None
        row.updated_at = utcnow()
    return len(rows)
