"""导师同步候选审核、增量发布、人工记录保护、CSV 导出/重新导入与审计。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import (
    ImportedMentor,
    MentorSyncCandidate,
    MentorSyncImportBatch,
    utcnow,
)
from app.services import audit_service, credential_service
from app.services.mentor_sync import dataset_builder
from app.services.mentor_sync import job_service
from app.services.mentor_sync.targets import host_allowed, official_hosts
from app.services.mentor_sync.validation import validate_candidate
from app.services.runtime_config_service import get_effective_settings

EDITABLE_FIELDS = {
    "name", "school", "college", "title", "research_interests", "public_contact",
    "profile_source", "homepage_status", "homepage_source", "homepage_note",
    "source_name", "source_url", "source_collected_at", "applicable_year", "credibility",
    "confidence_note", "summary", "summary_source", "tags", "department",
}
GENERATED_ID_PREFIXES = ("men_att_", "men_web_", "men_sync_")
HEADER_ALIASES: dict[str, set[str]] = {
    "id": {"id", "导师id", "记录id"},
    "name": {"name", "姓名", "导师姓名"},
    "school": {"school", "学校", "院校"},
    "college": {"college", "学院", "院系", "系所"},
    "title": {"title", "职称", "人才帽子"},
    "research_interests": {"research_interests", "研究方向", "研究兴趣"},
    "lab": {"lab", "课题组/实验室", "实验室"},
    "recent_publications": {"recent_publications", "近期论文", "论文"},
    "profile_source": {"profile_source", "个人主页", "导师个人主页"},
    "public_contact": {"public_contact", "公开联系方式", "公开邮箱"},
    "recruitment_info": {"recruitment_info", "招生信息"},
    "source_name": {"source_name", "来源名称"},
    "source_url": {"source_url", "来源链接"},
    "source_collected_at": {"source_collected_at", "采集日期", "来源采集时间"},
    "source_note": {"source_note", "来源说明"},
    "applicable_year": {"applicable_year", "适用年份"},
    "credibility": {"credibility", "可信度"},
    "confidence_note": {"confidence_note", "可信度说明", "核验说明"},
    "homepage_status": {"homepage_status", "主页状态"},
    "homepage_source": {"homepage_source", "主页来源"},
    "homepage_note": {"homepage_note", "主页说明"},
    "tags": {"tags", "标签"},
    "summary": {"summary", "摘要", "简单摘要"},
}
_ALIAS_LOOKUP = {re.sub(r"\s+", "", alias.lower()): field for field, aliases in HEADER_ALIASES.items() for alias in aliases}


def _norm_key(school: Any, name: Any) -> str:
    return dataset_builder.manual_record_key(school, name)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[,，、;；\n]", str(value or "")) if item.strip()]


def serialize_candidate(candidate: MentorSyncCandidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "job_id": candidate.job_id,
        "unit_id": candidate.unit_id,
        "fingerprint": candidate.fingerprint,
        "name": candidate.name,
        "school": candidate.school,
        "college": candidate.college,
        "department": candidate.department,
        "title": candidate.title,
        "research_interests": list(candidate.research_interests_json or []),
        "public_contact": candidate.public_contact,
        "profile_source": candidate.profile_source,
        "homepage_status": candidate.homepage_status,
        "homepage_source": candidate.homepage_source,
        "homepage_note": candidate.homepage_note,
        "source_name": candidate.source_name,
        "source_url": candidate.source_url,
        "source_collected_at": candidate.source_collected_at,
        "applicable_year": candidate.applicable_year,
        "credibility": candidate.credibility,
        "confidence_note": candidate.confidence_note,
        "summary": candidate.summary,
        "summary_source": candidate.summary_source,
        "llm_model": candidate.llm_model,
        "evidence_url": candidate.evidence_url,
        "evidence_excerpt": candidate.evidence_excerpt,
        "field_evidence": candidate.field_evidence_json or {},
        "raw_facts": candidate.raw_facts_json or {},
        "validation": candidate.validation_json or {},
        "status": candidate.status,
        "manual_edited": bool(candidate.manual_edited),
        "review_note": candidate.review_note,
        "reviewed_by_admin_id": candidate.reviewed_by_admin_id,
        "reviewed_at": _iso(candidate.reviewed_at),
        "published_record_id": candidate.published_record_id,
        "created_at": _iso(candidate.created_at),
        "updated_at": _iso(candidate.updated_at),
    }


def list_candidates(
    db: Session,
    *,
    status: str | None = None,
    school: str | None = None,
    college: str | None = None,
    q: str | None = None,
    job_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    stmt = select(MentorSyncCandidate).order_by(MentorSyncCandidate.created_at.desc())
    if status:
        stmt = stmt.where(MentorSyncCandidate.status == status)
    if school:
        stmt = stmt.where(MentorSyncCandidate.school == school)
    if college:
        stmt = stmt.where(MentorSyncCandidate.college == college)
    if job_id:
        stmt = stmt.where(MentorSyncCandidate.job_id == job_id)
    rows = list(db.scalars(stmt).all())
    keyword = _clean(q).lower()
    if keyword:
        rows = [
            row for row in rows
            if keyword in f"{row.name} {row.school} {row.college or ''} {row.title or ''} {row.summary or ''} {row.profile_source or ''}".lower()
        ]
    total = len(rows)
    start = (page - 1) * page_size
    return {"items": [serialize_candidate(row) for row in rows[start : start + page_size]], "total": total, "page": page, "page_size": page_size}


def get_candidate(db: Session, candidate_id: str) -> dict[str, Any]:
    row = db.get(MentorSyncCandidate, candidate_id)
    if row is None:
        raise AppError(404, "candidate_not_found", "候选导师不存在")
    return {"item": serialize_candidate(row)}


def candidate_to_dict(candidate: MentorSyncCandidate) -> dict[str, Any]:
    return {
        "name": candidate.name,
        "school": candidate.school,
        "college": candidate.college,
        "department": candidate.department,
        "title": candidate.title,
        "research_interests": list(candidate.research_interests_json or []),
        "public_contact": candidate.public_contact,
        "profile_source": candidate.profile_source,
        "homepage_status": candidate.homepage_status,
        "homepage_source": candidate.homepage_source,
        "homepage_note": candidate.homepage_note,
        "source_name": candidate.source_name,
        "source_url": candidate.source_url,
        "source_collected_at": candidate.source_collected_at,
        "applicable_year": candidate.applicable_year,
        "credibility": candidate.credibility,
        "confidence_note": candidate.confidence_note,
        "summary": candidate.summary,
        "summary_source": candidate.summary_source,
        "llm_model": candidate.llm_model,
        "evidence_url": candidate.evidence_url,
        "evidence_excerpt": candidate.evidence_excerpt,
        "field_evidence": candidate.field_evidence_json or {},
        "tags": [row.school for row in [candidate]],
    }


def _audit(db: Session, action: str, admin: Any, *, target_type: str = "mentor_sync_candidate", target_id: str | None = None, detail: dict[str, Any] | None = None) -> None:
    audit_service.write_audit(
        db,
        action,
        actor_type="admin" if admin is not None else "system",
        actor_id=getattr(admin, "id", None),
        actor_username=getattr(admin, "username", None),
        target_type=target_type,
        target_id=target_id,
        detail=detail,
    )


def edit_candidate(db: Session, candidate_id: str, payload: dict[str, Any], admin: Any) -> dict[str, Any]:
    candidate = db.get(MentorSyncCandidate, candidate_id)
    if candidate is None:
        raise AppError(404, "candidate_not_found", "候选导师不存在")
    if candidate.status == "published":
        raise AppError(409, "candidate_published", "已发布候选不可编辑，请通过数据集导入或人工覆盖维护")
    settings = get_effective_settings()
    allowed_hosts = official_hosts(settings)
    changed_fields: list[str] = []
    for field, value in payload.items():
        if field not in EDITABLE_FIELDS:
            continue
        if field == "research_interests":
            candidate.research_interests_json = _split_list(value)[:12]
        elif field == "tags":
            candidate.raw_facts_json = {**(candidate.raw_facts_json or {}), "tags": _split_list(value)[:16]}
        elif field == "applicable_year":
            try:
                year = int(value)
                if not 2000 <= year <= 2100:
                    raise ValueError
                candidate.applicable_year = year
            except (TypeError, ValueError) as exc:
                raise AppError(422, "invalid_year", "适用年份需为 2000-2100 的整数") from exc
        elif field in {"profile_source", "source_url", "evidence_url"}:
            setattr(candidate, field, _clean(value) or None)
        else:
            setattr(candidate, field, value if field in {"public_contact"} else (_clean(value) or None))
        changed_fields.append(field)
    if "summary" in changed_fields:
        candidate.summary_source = "manual"
        candidate.llm_model = None
    candidate.manual_edited = True
    candidate.updated_at = utcnow()
    data = candidate_to_dict(candidate)
    validation = validate_candidate(data, allowed_hosts=allowed_hosts)
    candidate.validation_json = validation
    candidate.status = validation["status"]
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_CANDIDATE_EDIT,
        admin,
        target_id=candidate.id,
        detail={"candidate_id": candidate.id, "changed_fields": changed_fields, "status": candidate.status},
    )
    db.commit()
    db.refresh(candidate)
    return {"item": serialize_candidate(candidate)}


def ignore_candidates(db: Session, ids: list[str], admin: Any, note: str | None = None) -> dict[str, Any]:
    rows: list[MentorSyncCandidate] = []
    for candidate_id in ids:
        row = db.get(MentorSyncCandidate, candidate_id)
        if row is None:
            continue
        row.status = "ignored"
        row.review_note = note
        row.reviewed_by_admin_id = getattr(admin, "id", None)
        row.reviewed_at = utcnow()
        row.updated_at = utcnow()
        rows.append(row)
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_CANDIDATE_IGNORE,
        admin,
        detail={"candidate_ids": [row.id for row in rows], "count": len(rows)},
    )
    db.commit()
    return {"ignored_ids": [row.id for row in rows], "ignored": len(rows)}


def _load_dataset_items(data_dir: Path) -> list[dict[str, Any]]:
    data = dataset_builder.read_json_file(data_dir / "mentors.json", {}) or {}
    return [item for item in data.get("items") or [] if isinstance(item, dict)]


def _manual_conflicts(db: Session, data_dir: Path, school: str, name: str) -> dict[str, Any]:
    key = _norm_key(school, name)
    for item in _load_dataset_items(data_dir):
        item_id = str(item.get("id") or "")
        if item_id.startswith("men_sync_"):
            # 同步自有条目允许在人工确认后更新
            continue
        if _norm_key(item.get("school"), item.get("name")) == key:
            if item_id.startswith(("men_att_", "men_web_")):
                return {
                    "type": "dataset_generated",
                    "id": item_id,
                    "row": item,
                    "message": "目标导师已存在于既有附件/联网整理条目，严格模式不覆盖；可改用 fill_missing 仅补空字段",
                }
            return {"type": "dataset_baseline", "id": item_id, "row": item, "message": "目标导师已存在于既有基线条目，受人工记录保护"}
    for record in dataset_builder.load_overrides(data_dir):
        if record.get("key") == key or (record.get("school") and record.get("name") and _norm_key(record.get("school"), record.get("name")) == key):
            return {"type": "manual_override", "id": record.get("id") or "", "row": record, "message": "目标导师存在人工维护覆盖记录，受保护"}
    imported = db.scalar(
        select(ImportedMentor).where(
            ImportedMentor.school == school,
            ImportedMentor.name == name,
            ImportedMentor.display_status == "visible",
            ImportedMentor.deleted_at.is_(None),
        )
    )
    if imported is not None:
        return {"type": "imported_mentor", "id": imported.id, "row": None, "message": "目标导师存在控制台导入记录，需先人工处理冲突"}
    return {}


def _approved_record_id(school: str, name: str) -> str:
    return "men_sync_" + hashlib.sha1(f"{school}|{name}".encode("utf-8")).hexdigest()[:10]


def _candidate_to_approved_record(candidate: MentorSyncCandidate, admin: Any, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    record = {
        "id": _approved_record_id(candidate.school, candidate.name),
        "name": candidate.name,
        "school": candidate.school,
        "college": candidate.college,
        "title": candidate.title,
        "research_interests": list(candidate.research_interests_json or []),
        "public_contact": candidate.public_contact,
        "profile_source": candidate.profile_source,
        "homepage_status": candidate.homepage_status,
        "homepage_source": candidate.homepage_source,
        "homepage_note": candidate.homepage_note,
        "source_name": candidate.source_name,
        "source_url": candidate.source_url,
        "source_collected_at": candidate.source_collected_at,
        "source_note": "",
        "applicable_year": candidate.applicable_year or 2026,
        "credibility": candidate.credibility,
        "confidence_note": candidate.confidence_note,
        "tags": list((candidate.raw_facts_json or {}).get("tags") or [candidate.school]),
        "summary": candidate.summary or "",
        "summary_source": candidate.summary_source,
        "llm_model": candidate.llm_model,
        "evidence_url": candidate.evidence_url,
        "evidence_excerpt": candidate.evidence_excerpt,
        "field_evidence": candidate.field_evidence_json or {},
        "reviewed_by": getattr(admin, "username", None) or getattr(admin, "id", None) or "admin",
        "reviewed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "manual_locked_fields": [],
        "manual_edited": bool(candidate.manual_edited),
    }
    if extra:
        record.update(extra)
    return record


def _backup_dataset_files(data_dir: Path) -> Path | None:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    backup_dir = data_dir.parent / "backups" / f"mentors_{timestamp}"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        copied = False
        for name in ("mentors.csv", "mentors.json", "manifest.json", "mentor_sync_approved.json", "mentor_manual_overrides.json"):
            source = data_dir / name
            if source.is_file():
                shutil.copy2(source, backup_dir / name)
                copied = True
        return backup_dir if copied else None
    except OSError:
        return None


def _restore_backup(data_dir: Path, backup_dir: Path | None) -> None:
    if backup_dir is None or not backup_dir.is_dir():
        return
    for name in ("mentors.csv", "mentors.json", "manifest.json", "mentor_sync_approved.json", "mentor_manual_overrides.json"):
        source = backup_dir / name
        if source.is_file():
            try:
                shutil.copy2(source, data_dir / name)
            except OSError:
                pass


def _rebuild_dataset_safely(data_dir: Path) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    backup_dir = _backup_dataset_files(data_dir)
    try:
        with job_service._dataset_lock:
            dataset_builder.configure_paths(data_dir)
            items, csv_text, stats = dataset_builder.write_dataset(data_dir)
        try:
            from app.knowledge.loader import get_loader

            get_loader().ensure_fresh()
        except Exception:  # noqa: BLE001
            pass
        return items, csv_text, stats
    except Exception as exc:  # noqa: BLE001
        _restore_backup(data_dir, backup_dir)
        raise AppError(500, "dataset_write_failed", "导师数据集写入失败，已回滚到原文件，请检查数据目录写权限") from exc


def _fill_missing_fields(existing_row: dict[str, Any], candidate: MentorSyncCandidate) -> dict[str, Any]:
    """仅针对人工记录中的空字段生成补齐值，锁定字段永不改写。"""

    fields: dict[str, Any] = {}
    mapping = {
        "college": candidate.college,
        "title": candidate.title,
        "research_interests": list(candidate.research_interests_json or []),
        "public_contact": candidate.public_contact,
        "recruitment_info": None,
        "profile_source": candidate.profile_source,
        "summary": candidate.summary,
        "confidence_note": candidate.confidence_note,
    }
    for field, value in mapping.items():
        if value in (None, "", []):
            continue
        if field == "profile_source" and existing_row.get("profile_source"):
            continue
        if not existing_row.get(field):
            fields[field] = value
    if "profile_source" in fields:
        if not existing_row.get("homepage_status") or existing_row.get("homepage_status") == "missing":
            fields["homepage_status"] = candidate.homepage_status
        if not existing_row.get("homepage_source") and candidate.homepage_source:
            fields["homepage_source"] = candidate.homepage_source
    return fields


def _publish_candidates(db: Session, candidates: list[MentorSyncCandidate], admin: Any, *, merge_mode: str = "strict") -> dict[str, Any]:
    settings = get_effective_settings()
    data_dir = job_service.knowledge_dir(settings)
    allowed_hosts = official_hosts(settings)
    data_dir.mkdir(parents=True, exist_ok=True)
    dataset_builder.configure_paths(data_dir)
    approved_records = dataset_builder.load_approved_records(data_dir)
    overrides = dataset_builder.load_overrides(data_dir)
    by_key = {_norm_key(record.get("school"), record.get("name")): record for record in approved_records}
    override_by_key = {str(record.get("key") or _norm_key(record.get("school"), record.get("name"))): record for record in overrides}
    dataset_rows = _load_dataset_items(data_dir)
    dataset_by_key = {_norm_key(item.get("school"), item.get("name")): item for item in dataset_rows}

    published_ids: list[str] = []
    record_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    approved_changed = False
    overrides_changed = False
    now_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    admin_name = getattr(admin, "username", None) or "admin"

    for candidate in candidates:
        if candidate.status not in {"pending_review", "pending", "conflict"}:
            skipped.append({"id": candidate.id, "reason_code": "invalid_state", "reason_message": f"候选状态为 {candidate.status}，不可确认发布"})
            continue
        data = candidate_to_dict(candidate)
        validation = validate_candidate(data, allowed_hosts=allowed_hosts)
        if validation["errors"]:
            candidate.status = "blocked"
            candidate.validation_json = validation
            skipped.append({"id": candidate.id, "reason_code": "validation_failed", "reason_message": "候选未通过规则校验", "errors": validation["errors"][:3]})
            continue
        key = _norm_key(candidate.school, candidate.name)
        conflict = _manual_conflicts(db, data_dir, candidate.school, candidate.name)
        if conflict:
            if merge_mode == "fill_missing":
                existing_row = dataset_by_key.get(key) or (
                    conflict.get("row") if conflict.get("type") == "dataset_baseline" and isinstance(conflict.get("row"), dict) else {}
                ) or {}
                fields = _fill_missing_fields(existing_row, candidate)
                if not fields:
                    skipped.append({"id": candidate.id, "reason_code": "manual_record_protected", "reason_message": "人工记录字段已完整，无空字段可补"})
                    candidate.status = "conflict"
                    continue
                locked = []
                existing_override = override_by_key.get(key)
                if existing_override and isinstance(existing_override.get("locked_fields"), list):
                    locked = existing_override["locked_fields"]
                    # 已锁定字段即便是空也不覆盖
                    for field in list(fields.keys()):
                        if field in locked:
                            fields.pop(field)
                    if not fields:
                        skipped.append({"id": candidate.id, "reason_code": "manual_record_protected", "reason_message": "空字段均属于人工锁定字段，未写入"})
                        candidate.status = "conflict"
                        continue
                if existing_override:
                    existing_override["fields"] = {**(existing_override.get("fields") or {}), **fields}
                    existing_override["updated_at"] = now_date
                    existing_override["updated_by"] = admin_name
                else:
                    record = {
                        "key": key,
                        "id": existing_row.get("id") or conflict.get("id") or "",
                        "school": candidate.school,
                        "name": candidate.name,
                        "fields": fields,
                        "locked_fields": ["name", "school"],
                        "updated_at": now_date,
                        "updated_by": admin_name,
                    }
                    overrides.append(record)
                    override_by_key[key] = record
                overrides_changed = True
                candidate.status = "published"
                candidate.reviewed_by_admin_id = getattr(admin, "id", None)
                candidate.reviewed_at = utcnow()
                candidate.published_record_id = existing_row.get("id") or conflict.get("id") or ""
                published_ids.append(candidate.id)
                record_ids.append(candidate.published_record_id or "")
                candidate.updated_at = utcnow()
                continue
            candidate.status = "conflict"
            skipped.append({"id": candidate.id, "reason_code": "manual_record_protected", "reason_message": conflict["message"]})
            continue

        record = _candidate_to_approved_record(candidate, admin)
        existing_approved = by_key.get(key)
        if existing_approved:
            locked = existing_approved.get("manual_locked_fields") if isinstance(existing_approved.get("manual_locked_fields"), list) else []
            for field in locked:
                if field in record and field in existing_approved:
                    record[field] = existing_approved[field]
            record["id"] = existing_approved.get("id") or record["id"]
            record["review_history"] = [
                *(existing_approved.get("review_history") or [])[-4:],
                {"reviewed_by": admin_name, "reviewed_at": record["reviewed_at"], "action": "confirmed"},
            ]
            approved_records[approved_records.index(existing_approved)] = record
        else:
            approved_records.append(record)
        by_key[key] = record
        approved_changed = True
        candidate.status = "published"
        candidate.reviewed_by_admin_id = getattr(admin, "id", None)
        candidate.reviewed_at = utcnow()
        candidate.published_record_id = record["id"]
        candidate.updated_at = utcnow()
        published_ids.append(candidate.id)
        record_ids.append(record["id"])

    if approved_changed or overrides_changed:
        dataset_builder.write_approved_and_overrides(
            approved_records if approved_changed else None,
            overrides if overrides_changed else None,
            data_dir=data_dir,
        )
        _rebuild_dataset_safely(data_dir)
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_CANDIDATE_CONFIRM,
        admin,
        detail={
            "candidate_ids": [candidate.id for candidate in candidates],
            "count": len(candidates),
            "published_ids": published_ids,
            "record_ids": record_ids,
            "skipped_reasons": [item.get("reason_code") for item in skipped],
            "merge_mode": merge_mode,
        },
    )
    db.commit()
    return {
        "published_ids": published_ids,
        "published": len(published_ids),
        "record_ids": record_ids,
        "skipped": skipped,
        "merge_mode": merge_mode,
    }


def confirm_candidate(db: Session, candidate_id: str, admin: Any, *, merge_mode: str = "strict") -> dict[str, Any]:
    candidate = db.get(MentorSyncCandidate, candidate_id)
    if candidate is None:
        raise AppError(404, "candidate_not_found", "候选导师不存在")
    if merge_mode not in {"strict", "fill_missing"}:
        raise AppError(422, "invalid_merge_mode", "merge_mode 仅支持 strict 或 fill_missing")
    result = _publish_candidates(db, [candidate], admin, merge_mode=merge_mode)
    if not result["published_ids"]:
        skipped = result["skipped"][0] if result["skipped"] else {}
        reason = skipped.get("reason_code") or "confirm_failed"
        message = skipped.get("reason_message") or "候选确认失败"
        if reason in {"manual_record_protected", "validation_failed", "invalid_state"}:
            raise AppError(409 if reason == "manual_record_protected" else 422, reason, message)
        raise AppError(422, reason, message)
    db.refresh(candidate)
    return {"published": True, "published_ids": result["published_ids"], "record_id": candidate.published_record_id, "item": serialize_candidate(candidate)}


def batch_confirm(db: Session, ids: list[str], admin: Any, *, merge_mode: str = "strict") -> dict[str, Any]:
    if merge_mode not in {"strict", "fill_missing"}:
        raise AppError(422, "invalid_merge_mode", "merge_mode 仅支持 strict 或 fill_missing")
    candidates: list[MentorSyncCandidate] = []
    missing: list[str] = []
    for candidate_id in ids:
        row = db.get(MentorSyncCandidate, candidate_id)
        if row is None:
            missing.append(candidate_id)
        else:
            candidates.append(row)
    if not candidates:
        raise AppError(404, "candidate_not_found", "未找到可确认的候选导师")
    result = _publish_candidates(db, candidates, admin, merge_mode=merge_mode)
    for candidate_id in missing:
        result["skipped"].append({"id": candidate_id, "reason_code": "not_found", "reason_message": "候选不存在"})
    return result


def export_dataset_csv(db: Session, admin: Any) -> dict[str, Any]:
    settings = get_effective_settings()
    data_dir = job_service.knowledge_dir(settings)
    with job_service._dataset_lock:
        dataset_builder.configure_paths(data_dir)
        items, csv_text, stats = dataset_builder.build()
    filename = f"mentors_{stats.get('updated_at', '').replace('-', '') or 'export'}.csv"
    content = "﻿" + csv_text
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_DATASET_EXPORT,
        admin,
        target_type="mentor_dataset",
        detail={"filename": filename, "count": len(items)},
    )
    db.commit()
    return {"filename": filename, "content": content, "count": len(items)}


def _decode_csv(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _map_header(header: str) -> str | None:
    return _ALIAS_LOOKUP.get(re.sub(r"\s+", "", str(header or "").strip().lower()))


def _row_to_record(mapped: dict[str, str], allowed_hosts: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    name = _clean(mapped.get("name"))
    school = _clean(mapped.get("school"))
    if not name or not school:
        return None, "缺少姓名或学校"
    profile_source = _clean(mapped.get("profile_source")) or None
    if profile_source and not host_allowed(profile_source, allowed_hosts):
        return None, "个人主页域名不在官方白名单内"
    homepage_status = _clean(mapped.get("homepage_status")) or ("official_verified" if profile_source else "missing")
    if homepage_status not in {"official_verified", "provided_unverified", "missing"}:
        return None, "homepage_status 取值非法"
    if homepage_status == "official_verified" and not profile_source:
        return None, "homepage_status=official_verified 需要提供主页链接"
    if homepage_status == "missing" and profile_source:
        return None, "homepage_status=missing 不应填写主页链接"
    credibility = _clean(mapped.get("credibility")) or "pending_verification"
    if credibility not in dataset_builder.VALID_CREDIBILITIES:
        return None, "credibility 取值非法"
    year = 2026
    if _clean(mapped.get("applicable_year")):
        try:
            year = int(_clean(mapped.get("applicable_year")))
            if not 2000 <= year <= 2100:
                raise ValueError
        except ValueError:
            return None, "applicable_year 需为 2000-2100 的整数"
    research = _split_list(mapped.get("research_interests"))[:12]
    tags = _split_list(mapped.get("tags"))[:16]
    if school not in tags:
        tags.insert(0, school)
    summary = _clean(mapped.get("summary"))[:400]
    publication_raw = _clean(mapped.get("recent_publications"))
    publications: list[dict[str, Any]] = []
    if publication_raw:
        try:
            parsed = json.loads(publication_raw)
            if isinstance(parsed, list):
                publications = [item for item in parsed if isinstance(item, dict)]
        except ValueError:
            publications = []
    record = {
        "id": _clean(mapped.get("id")) or _approved_record_id(school, name),
        "name": name,
        "school": school,
        "college": _clean(mapped.get("college")) or None,
        "title": _clean(mapped.get("title")) or None,
        "research_interests": research,
        "lab": _clean(mapped.get("lab")) or None,
        "recent_publications": publications,
        "profile_source": profile_source,
        "public_contact": _clean(mapped.get("public_contact")) or None,
        "recruitment_info": _clean(mapped.get("recruitment_info")) or None,
        "source_name": _clean(mapped.get("source_name")) or "控制台 CSV 导入",
        "source_url": _clean(mapped.get("source_url")) or (profile_source or ""),
        "source_collected_at": _clean(mapped.get("source_collected_at")) or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "source_note": _clean(mapped.get("source_note")),
        "applicable_year": year,
        "credibility": credibility,
        "confidence_note": _clean(mapped.get("confidence_note")) or "来自控制台 CSV 重新导入，待人工复核。",
        "homepage_status": homepage_status,
        "homepage_source": _clean(mapped.get("homepage_source")) or ("控制台 CSV 导入" if profile_source else ""),
        "homepage_note": _clean(mapped.get("homepage_note")),
        "tags": tags,
        "summary": summary,
        "summary_source": "manual",
        "origin": "manual_import",
        "manual_edited": True,
    }
    return record, None


def import_dataset_csv(
    db: Session,
    *,
    filename: str,
    data: bytes,
    mode: str,
    admin: Any,
) -> dict[str, Any]:
    settings = get_effective_settings()
    max_bytes = int(getattr(settings, "mentor_sync_max_import_bytes", 10 * 1024 * 1024) or 10 * 1024 * 1024)
    max_rows = int(getattr(settings, "mentor_sync_max_import_rows", 5000) or 5000)
    if not filename:
        raise AppError(422, "missing_filename", "请选择要导入的 CSV 文件")
    if len(data) > max_bytes:
        raise AppError(413, "file_too_large", "CSV 文件超过大小上限")
    if mode not in {"upsert_new", "fill_missing", "skip_existing"}:
        raise AppError(422, "invalid_mode", "mode 仅支持 upsert_new/fill_missing/skip_existing")
    text = _decode_csv(data)
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise AppError(422, "invalid_csv", "CSV 缺少表头")
    headers = [_map_header(item) for item in reader.fieldnames]
    if "name" not in headers or "school" not in headers:
        raise AppError(422, "invalid_headers", "CSV 至少需要包含可识别的姓名与学校列")
    rows = list(reader)
    if len(rows) > max_rows:
        raise AppError(422, "too_many_rows", f"单次最多导入 {max_rows} 行")
    allowed_hosts = official_hosts(settings)
    data_dir = job_service.knowledge_dir(settings)
    data_dir.mkdir(parents=True, exist_ok=True)
    dataset_builder.configure_paths(data_dir)
    approved_records = dataset_builder.load_approved_records(data_dir)
    overrides = dataset_builder.load_overrides(data_dir)
    dataset_rows = _load_dataset_items(data_dir)
    dataset_by_key = {_norm_key(item.get("school"), item.get("name")): item for item in dataset_rows}
    baseline_keys = {
        _norm_key(item.get("school"), item.get("name"))
        for item in dataset_rows
        if not str(item.get("id") or "").startswith(GENERATED_ID_PREFIXES)
    }
    override_by_key = {
        str(record.get("key") or _norm_key(record.get("school"), record.get("name"))): record
        for record in overrides
    }
    approved_by_key = {_norm_key(record.get("school"), record.get("name")): record for record in approved_records}

    added = updated = skipped = conflicts = 0
    errors: list[dict[str, Any]] = []
    approved_changed = False
    overrides_changed = False
    now_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    admin_name = getattr(admin, "username", None) or "admin"

    for index, raw_row in enumerate(rows, start=2):
        mapped: dict[str, str] = {}
        for key, value in raw_row.items():
            target = _map_header(key)
            if target:
                mapped[target] = "" if value is None else str(value)
        record, error = _row_to_record(mapped, allowed_hosts)
        if error or record is None:
            errors.append({"row": index, "reason": error or "数据不合法"})
            continue
        key = _norm_key(record["school"], record["name"])
        is_manual = key in baseline_keys or key in override_by_key or bool(
            db.scalar(
                select(ImportedMentor.id).where(
                    ImportedMentor.school == record["school"],
                    ImportedMentor.name == record["name"],
                    ImportedMentor.display_status == "visible",
                    ImportedMentor.deleted_at.is_(None),
                )
            )
        )
        if mode == "skip_existing" and (key in dataset_by_key or key in approved_by_key):
            skipped += 1
            continue
        if mode == "upsert_new":
            if is_manual:
                conflicts += 1
                errors.append({"row": index, "reason": "manual_record_protected：人工维护记录不可被导入覆盖"})
                continue
            existing = approved_by_key.get(key)
            if existing is not None:
                record["review_history"] = [
                    *(existing.get("review_history") or [])[-4:],
                    {"reviewed_by": admin_name, "reviewed_at": now_date, "action": "imported"},
                ]
                approved_records[approved_records.index(existing)] = record
                updated += 1
            else:
                if key in dataset_by_key:
                    conflicts += 1
                    errors.append({"row": index, "reason": "目标记录由脚本生成条目占用，请先人工核对"})
                    continue
                approved_records.append(record)
                added += 1
            approved_by_key[key] = record
            approved_changed = True
        else:  # fill_missing
            existing_row = dataset_by_key.get(key) or {}
            fields: dict[str, Any] = {}
            for field in ("college", "title", "research_interests", "public_contact", "profile_source", "summary", "confidence_note", "homepage_status", "homepage_source"):
                value = record.get(field)
                if value in (None, "", []):
                    continue
                if not existing_row.get(field):
                    fields[field] = value
            if not existing_row:
                if is_manual:
                    conflicts += 1
                    errors.append({"row": index, "reason": "未找到可补空的人工记录行"})
                    continue
                approved_records.append(record)
                approved_by_key[key] = record
                added += 1
                approved_changed = True
                continue
            if not fields:
                skipped += 1
                continue
            existing_override = override_by_key.get(key)
            if existing_override:
                locked = existing_override.get("locked_fields") if isinstance(existing_override.get("locked_fields"), list) else []
                for field in list(fields.keys()):
                    if field in locked:
                        fields.pop(field)
                if not fields:
                    skipped += 1
                    continue
                existing_override["fields"] = {**(existing_override.get("fields") or {}), **fields}
                existing_override["updated_at"] = now_date
                existing_override["updated_by"] = admin_name
            else:
                entry = {
                    "key": key,
                    "id": existing_row.get("id") or "",
                    "school": record["school"],
                    "name": record["name"],
                    "fields": fields,
                    "locked_fields": ["name", "school"],
                    "updated_at": now_date,
                    "updated_by": admin_name,
                }
                overrides.append(entry)
                override_by_key[key] = entry
            overrides_changed = True
            updated += 1

    if approved_changed or overrides_changed:
        dataset_builder.write_approved_and_overrides(
            approved_records if approved_changed else None,
            overrides if overrides_changed else None,
            data_dir=data_dir,
        )
        _rebuild_dataset_safely(data_dir)
    batch = MentorSyncImportBatch(
        filename=Path(filename).name[:255],
        mode=mode,
        row_count=len(rows),
        added=added,
        updated=updated,
        skipped=skipped,
        conflicts=conflicts,
        errors_json=errors[:100],
        operator_admin_id=getattr(admin, "id", None),
        created_at=utcnow(),
    )
    db.add(batch)
    db.flush()
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_DATASET_IMPORT,
        admin,
        target_type="mentor_dataset",
        target_id=batch.id,
        detail={
            "batch_id": batch.id,
            "filename": batch.filename,
            "mode": mode,
            "row_count": len(rows),
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "conflicts": conflicts,
            "error_count": len(errors),
        },
    )
    db.commit()
    return {
        "batch_id": batch.id,
        "filename": batch.filename,
        "mode": mode,
        "count": len(rows),
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "conflicts": conflicts,
        "errors": errors[:100],
    }
