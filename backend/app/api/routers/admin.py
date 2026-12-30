"""运营控制台管理接口（前缀 `/api/admin`，除登录外全部要求管理员 JWT `scope=admin`）。

接口分组：
- 认证：`POST /auth/login`、`GET /auth/me`、`POST /auth/change-password`；
- 概览：`GET /overview`；
- 知识条目：`GET/POST /knowledge-entries`、`GET/PATCH/DELETE /knowledge-entries/{id}`；
- 精选链接：`GET/POST /curated-links`、`GET/PATCH/DELETE /curated-links/{id}`；
- 数据源：`GET/POST /sources`、`GET/PATCH/DELETE /sources/{id}`、`POST /sources/{id}/sync`、
  `POST /sources/{id}/refresh` 与 `GET /sources/{id}/refresh/latest`（导师评价网一键拉取/更新）；
- 同步任务与记录：`GET/POST/PATCH/DELETE /sync-tasks*`、`POST /sync-tasks/{id}/run`、
  `GET /sync-records*`、`POST /sync-records/{id}/retry`；
- 发布记录：`GET /publish-records*`、`GET/PATCH /publish-records/{id}`；
- 审计日志：`GET /audit-logs`。

安全约定：未登录 401 `unauthorized`；学生 token 或非管理员 403 `admin_required`；凭证字段只返回配置状态
（`credential_status`，仅环境变量名与布尔值），绝不回显明文；所有增删改/同步/发布动作写入审计日志。
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, File, Form, Query, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import CurrentAdmin, DbSession
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError
from app.core.security import hash_password, verify_password
from app.db.models import (
    AdminUser,
    AuditLog,
    CrawlCandidate,
    CrawlTask,
    CuratedLink,
    KnowledgeEntry,
    KnowledgeSource,
    PublishRecord,
    StudentProfile,
    StudentVoteHash,
    SyncRecord,
    SyncTask,
    User,
    new_id,
    utcnow,
)
from app.services import (
    admin_service,
    audit_service,
    credential_service,
    curated_link_service,
    daoshipingjia_sync_service,
    entry_service,
    feishu_service,
    file_import_service,
    help_publish_service,
    llm_usage_service,
    mentor_import_service,
    mentor_review_service,
    monitor_service,
    sync_service,
    student_profile_service,
    vote_hash_service,
    vote_submission_service,
)
from app.services.credibility import VALID_CREDIBILITIES
from app.services.feishu_service import FeishuError
from app.schemas import _validate_free_dict, _validate_string_list

router = APIRouter(prefix="/admin", tags=["admin"])

_CREDIBILITY_LITERAL = Literal[
    "official_verified", "historical_reference", "pending_verification", "ai_suggestion", "missing_info"
]
_DISPLAY_LITERAL = Literal["visible", "hidden", "offline"]
_SOURCE_TYPE_LITERAL = Literal["feishu_bitable", "feishu_doc", "baoyanwang", "daoshipingjia", "manual"]
_ENTRY_TYPE_LITERAL = Literal[
    "manual", "bitable_record", "document", "baoyanwang_update", "policy", "university", "camp", "mentor"
]
_TRIGGER_MODE_LITERAL = Literal["manual", "scheduled"]


def _paginate(items: list, page: int, page_size: int) -> dict:
    """页码分页包装：返回 {items, total, page, page_size}。"""

    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start : start + page_size], "total": total, "page": page, "page_size": page_size}


def _validate_year(value: int | None, field: str = "applicable_year") -> int | None:
    """校验适用年份在 2000-2100 之间（None 允许）。"""

    if value is None:
        return None
    if not 2000 <= int(value) <= 2100:
        raise AppError(422, "invalid_year", f"{field} 需为 2000-2100 的整数年份")
    return int(value)


# ======================================================================================
# 请求模型
# ======================================================================================


class AdminLoginInput(BaseModel):
    """管理员登录请求模型：用户名与密码（不记录密码到日志/审计）。"""

    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordInput(BaseModel):
    """管理员改密请求模型：新密码至少 12 位；不写入审计明文。"""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class KnowledgeEntryCreateInput(BaseModel):
    """手工新建知识条目请求模型；联系方式明文仅入库供内部最小必要使用，响应只返回掩码状态。"""

    title: str = Field(min_length=1, max_length=250)
    entry_type: _ENTRY_TYPE_LITERAL = "manual"
    summary: str | None = Field(default=None, max_length=2000)
    content: str | None = Field(default=None, max_length=20000)
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    teacher: str | None = Field(default=None, max_length=128)
    research_directions: list[str] = Field(default_factory=list)
    assessment_result: str | None = Field(default=None, max_length=2000)
    contact_info: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)
    reputation: str | None = Field(default=None, max_length=2000)
    discovery_channel: str | None = Field(default=None, max_length=256)
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    source_id: str | None = None
    source_url: str | None = Field(default=None, max_length=500)
    source_name: str | None = Field(default=None, max_length=120)
    applicable_year: int | None = None
    source_updated_at: str | None = Field(default=None, max_length=64)
    credibility: _CREDIBILITY_LITERAL = "pending_verification"
    confidence_note: str | None = Field(default=None, max_length=1000)
    tags: list[str] = Field(default_factory=list)
    display_status: _DISPLAY_LITERAL = "visible"

    @field_validator("extra_fields")
    @classmethod
    def validate_extra_fields(cls, value: Any, info) -> Any:
        """限制 extra_fields 的键数、嵌套深度与序列化大小。"""
        return _validate_free_dict(value, info.field_name)

    @field_validator("tags", "research_directions")
    @classmethod
    def validate_text_lists(cls, value: Any, info) -> Any:
        """限制标签/研究方向列表条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class KnowledgeEntryUpdateInput(BaseModel):
    """知识条目编辑请求模型：全部字段可选；`contact_info` 留空/省略表示不修改原值。"""

    title: str | None = Field(default=None, min_length=1, max_length=250)
    entry_type: _ENTRY_TYPE_LITERAL | None = None
    summary: str | None = Field(default=None, max_length=2000)
    content: str | None = Field(default=None, max_length=20000)
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    teacher: str | None = Field(default=None, max_length=128)
    research_directions: list[str] | None = None
    assessment_result: str | None = Field(default=None, max_length=2000)
    contact_info: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)
    reputation: str | None = Field(default=None, max_length=2000)
    discovery_channel: str | None = Field(default=None, max_length=256)
    extra_fields: dict[str, Any] | None = None
    source_id: str | None = None
    source_url: str | None = Field(default=None, max_length=500)
    source_name: str | None = Field(default=None, max_length=120)
    applicable_year: int | None = None
    source_updated_at: str | None = Field(default=None, max_length=64)
    credibility: _CREDIBILITY_LITERAL | None = None
    confidence_note: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    display_status: _DISPLAY_LITERAL | None = None

    @field_validator("extra_fields")
    @classmethod
    def validate_extra_fields_update(cls, value: Any, info) -> Any:
        """限制 extra_fields 的键数、嵌套深度与序列化大小。"""
        return _validate_free_dict(value, info.field_name)

    @field_validator("tags", "research_directions")
    @classmethod
    def validate_text_lists_update(cls, value: Any, info) -> Any:
        """限制标签/研究方向列表条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class CuratedLinkCreateInput(BaseModel):
    """私人评价链接新建请求模型；字段完整校验（URL/年份/更新日期/可信度/访问状态）在服务层执行。"""

    title: str = Field(min_length=1, max_length=250)
    url: str = Field(default="", max_length=500)
    source_name: str = Field(min_length=1, max_length=120)
    source_note: str = Field(default="", max_length=1000)
    applicable_year: int | None = None
    updated_date: str | None = Field(default=None, max_length=32)
    credibility: str = "pending_verification"
    note: str = Field(default="", max_length=1000)
    tags: list[str] = Field(default_factory=list)
    access_status: str = "unverified"
    display_status: _DISPLAY_LITERAL = "visible"
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    teacher: str | None = Field(default=None, max_length=128)
    direction: str | None = Field(default=None, max_length=512)
    degree: str | None = Field(default=None, max_length=64)
    teacher_title: str | None = Field(default=None, max_length=64)
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    entry_kind: str = Field(default="link", max_length=32)
    homepage_url: str | None = Field(default=None, max_length=500)
    public_contact: str | None = Field(default=None, max_length=512)
    review_payload: dict[str, Any] = Field(default_factory=dict)
    mentor_id: str | None = Field(default=None, max_length=128)

    @field_validator("tags")
    @classmethod
    def validate_link_tags(cls, value: Any, info) -> Any:
        """限制私人评价链接标签数量与单项长度。"""
        return _validate_string_list(value, info.field_name)

    @field_validator("extra_fields")
    @classmethod
    def validate_link_extra(cls, value: Any, info) -> Any:
        """限制私人评价链接扩展字段结构。"""
        return _validate_free_dict(value, info.field_name)


class CuratedLinkUpdateInput(BaseModel):
    """私人评价链接编辑请求模型：全部字段可选，仅更新传入字段。"""

    title: str | None = Field(default=None, min_length=1, max_length=250)
    url: str | None = Field(default=None, max_length=500)
    source_name: str | None = Field(default=None, max_length=120)
    source_note: str | None = Field(default=None, max_length=1000)
    applicable_year: int | None = None
    updated_date: str | None = Field(default=None, max_length=32)
    credibility: str | None = None
    note: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    access_status: str | None = None
    display_status: _DISPLAY_LITERAL | None = None
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    teacher: str | None = Field(default=None, max_length=128)
    direction: str | None = Field(default=None, max_length=512)
    degree: str | None = Field(default=None, max_length=64)
    teacher_title: str | None = Field(default=None, max_length=64)
    extra_fields: dict[str, Any] | None = None
    entry_kind: str | None = Field(default=None, max_length=32)
    homepage_url: str | None = Field(default=None, max_length=500)
    public_contact: str | None = Field(default=None, max_length=512)
    review_payload: dict[str, Any] | None = None
    mentor_id: str | None = Field(default=None, max_length=128)

    @field_validator("tags")
    @classmethod
    def validate_link_tags_update(cls, value: Any, info) -> Any:
        """限制私人评价链接标签数量与单项长度。"""
        return _validate_string_list(value, info.field_name)

    @field_validator("extra_fields")
    @classmethod
    def validate_link_extra_update(cls, value: Any, info) -> Any:
        """限制私人评价链接扩展字段结构。"""
        return _validate_free_dict(value, info.field_name)


class SourceCreateInput(BaseModel):
    """数据源新建请求模型；`config` 仅允许非敏感键，凭证通过环境变量/独立文件注入。"""

    name: str = Field(min_length=1, max_length=128)
    source_type: _SOURCE_TYPE_LITERAL
    url: str = Field(default="", max_length=500)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    display_status: _DISPLAY_LITERAL = "visible"
    sync_enabled: bool = False
    interval_minutes: int | None = Field(default=None, ge=5, le=525600)
    applicable_year: int | None = None
    default_credibility: _CREDIBILITY_LITERAL = "pending_verification"

    @field_validator("config")
    @classmethod
    def validate_source_config(cls, value: Any, info) -> Any:
        """限制数据源 config 的键数、嵌套深度与序列化大小。"""
        return _validate_free_dict(value, info.field_name)


class SourceUpdateInput(BaseModel):
    """数据源编辑请求模型：全部字段可选；`config` 含敏感键会被拒绝。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    source_type: _SOURCE_TYPE_LITERAL | None = None
    url: str | None = Field(default=None, max_length=500)
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    display_status: _DISPLAY_LITERAL | None = None
    sync_enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=525600)
    applicable_year: int | None = None
    default_credibility: _CREDIBILITY_LITERAL | None = None

    @field_validator("config")
    @classmethod
    def validate_source_config_update(cls, value: Any, info) -> Any:
        """限制数据源 config 的键数、嵌套深度与序列化大小。"""
        return _validate_free_dict(value, info.field_name)


class SyncTaskCreateInput(BaseModel):
    """同步任务新建请求模型：关联数据源，配置手动/定时与间隔（>=5 分钟）。"""

    source_id: str
    name: str | None = Field(default=None, max_length=128)
    enabled: bool = True
    trigger_mode: _TRIGGER_MODE_LITERAL = "manual"
    interval_minutes: int | None = Field(default=None, ge=5, le=525600)


class SyncTaskUpdateInput(BaseModel):
    """同步任务编辑请求模型：全部字段可选。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    trigger_mode: _TRIGGER_MODE_LITERAL | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=525600)


class PublishRecordUpdateInput(BaseModel):
    """管理员补录发布记录请求模型：外部链接仅 http/https；不虚构自动成功。"""

    external_url: str | None = Field(default=None, max_length=500)
    receipt_code: str | None = Field(default=None, max_length=128)
    result_message: str | None = Field(default=None, max_length=1000)
    mark_recorded_manual: bool = False


# ======================================================================================
# 认证接口
# ======================================================================================


@router.post("/auth/login")
def admin_login(payload: AdminLoginInput, db: DbSession):
    """管理员登录 `POST /api/admin/auth/login`（公开）。

    请求体 `{username, password}`；无任何管理员时返回 503 `admin_not_configured`；
    校验失败统一 401 `invalid_credentials`（不区分用户名/密码错误）并记录审计（仅用户名，不记密码）；
    成功签发 `scope=admin` JWT 并返回 `{token, admin}`。
    """

    if not admin_service.any_admin_exists(db):
        raise AppError(
            503,
            "admin_not_configured",
            "管理员账号尚未初始化，请联系系统管理员处理",
        )
    admin = admin_service.authenticate_admin(db, payload.username, payload.password)
    if admin is None:
        audit_service.write_audit(
            db,
            audit_service.ACTION_ADMIN_LOGIN_FAILED,
            actor_type="admin",
            actor_username=payload.username.strip()[:64],
            detail={"reason": "invalid_credentials"},
        )
        db.commit()
        raise AppError(401, "invalid_credentials", "管理员用户名或密码错误")
    token = admin_service.issue_admin_token(admin)
    audit_service.write_audit(
        db,
        audit_service.ACTION_ADMIN_LOGIN,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="admin_user",
        target_id=admin.id,
    )
    db.commit()
    return {"token": token, "admin": admin_service.serialize_admin(admin)}


@router.get("/auth/me")
def admin_me(admin: CurrentAdmin):
    """当前管理员信息 `GET /api/admin/auth/me`（需管理员）。"""

    return admin_service.serialize_admin(admin)


@router.post("/auth/change-password")
def admin_change_password(payload: ChangePasswordInput, admin: CurrentAdmin, db: DbSession):
    """管理员改密 `POST /api/admin/auth/change-password`（需管理员）。

    校验当前密码（错误 401 `invalid_credentials`），更新 PBKDF2 哈希并写审计 `admin.change_password`；
    旧 token 仍可用至过期（建议改密后重新登录）。
    """

    if not verify_password(payload.current_password, admin.password_hash):
        raise AppError(401, "invalid_credentials", "当前密码不正确")
    admin.password_hash = hash_password(payload.new_password)
    audit_service.write_audit(
        db,
        audit_service.ACTION_ADMIN_CHANGE_PASSWORD,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="admin_user",
        target_id=admin.id,
    )
    db.commit()
    return {"ok": True}


# ======================================================================================
# 概览
# ======================================================================================


@router.get("/overview")
def admin_overview(admin: CurrentAdmin, db: DbSession):
    """控制台概览 `GET /api/admin/overview`（需管理员）：各模块计数、最近失败同步与数据源状态摘要。"""

    _ = admin
    entries_total = db.scalar(select(func.count()).select_from(KnowledgeEntry)) or 0
    entries_visible = db.scalar(
        select(func.count()).select_from(KnowledgeEntry).where(KnowledgeEntry.display_status == "visible")
    ) or 0
    links_total = db.scalar(select(func.count()).select_from(CuratedLink)) or 0
    links_visible = db.scalar(
        select(func.count()).select_from(CuratedLink).where(CuratedLink.display_status == "visible")
    ) or 0
    sources = db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at.asc())).all()
    tasks = db.scalars(select(SyncTask)).all()
    records_total = db.scalar(select(func.count()).select_from(SyncRecord)) or 0
    records_failed = db.scalar(
        select(func.count()).select_from(SyncRecord).where(SyncRecord.status == "failed")
    ) or 0
    publish_total = db.scalar(select(func.count()).select_from(PublishRecord)) or 0
    publish_pending = db.scalar(
        select(func.count()).select_from(PublishRecord).where(PublishRecord.status == "manual_pending")
    ) or 0
    audit_total = db.scalar(select(func.count()).select_from(AuditLog)) or 0
    recent_failures = db.scalars(
        select(SyncRecord).where(SyncRecord.status == "failed").order_by(SyncRecord.started_at.desc()).limit(5)
    ).all()
    secrets = credential_service.active_secret_values()

    # 追加的运营概览字段（仅加法，既有 counts 键与类型保持不变）
    monitor_summary: dict[str, Any]
    try:
        monitor_summary = monitor_service.build_summary(db)
    except Exception:  # noqa: BLE001
        monitor_summary = {
            "users": {},
            "usage": {},
            "operations": {},
            "config_flags": {},
        }
    monitor_users = monitor_summary.get("users") or {}
    crawl_tasks_total = int(db.scalar(select(func.count()).select_from(CrawlTask)) or 0)
    crawl_pending = int(
        db.scalar(
            select(func.count()).select_from(CrawlCandidate).where(CrawlCandidate.status == "pending")
        )
        or 0
    )
    latest_crawl = db.scalar(select(CrawlTask).order_by(CrawlTask.created_at.desc()).limit(1))
    crawl_candidate_counts = {
        "pending": 0,
        "verifying": 0,
        "verified": 0,
        "rejected": 0,
        "published": 0,
        "discarded": 0,
    }
    for status_value, count_value in db.execute(
        select(CrawlCandidate.status, func.count()).group_by(CrawlCandidate.status)
    ).all():
        if str(status_value) in crawl_candidate_counts:
            crawl_candidate_counts[str(status_value)] = int(count_value or 0)
    crawl_summary = {
        "tasks_total": crawl_tasks_total,
        "candidates_pending": crawl_pending,
        "candidate_counts": crawl_candidate_counts,
        "latest_task": (
            {
                "id": latest_crawl.id,
                "status": latest_crawl.status,
                "progress_percent": int(latest_crawl.progress_percent or 0),
                "current_phase": latest_crawl.current_phase,
                "started_at": latest_crawl.started_at.isoformat() if latest_crawl.started_at else None,
                "finished_at": latest_crawl.finished_at.isoformat() if latest_crawl.finished_at else None,
                "summary": credential_service.redact_sensitive(latest_crawl.summary, secrets) or "",
                "target_schools": latest_crawl.target_schools or [],
            }
            if latest_crawl is not None
            else None
        ),
    }
    try:
        llm_usage_payload = llm_usage_service.overview_usage_summary(db)
    except Exception:  # noqa: BLE001
        llm_usage_payload = {
            "configured": False,
            "provider": "disabled",
            "model": None,
            "balance": None,
            "local_usage": {"today": {}, "total": {}, "last_call_at": None, "definition": ""},
        }
    return {
        "counts": {
            "entries_total": entries_total,
            "entries_visible": entries_visible,
            "curated_links_total": links_total,
            "curated_links_visible": links_visible,
            "sources_total": len(sources),
            "sources_enabled": sum(1 for s in sources if s.enabled),
            "sources_failed": sum(1 for s in sources if s.last_sync_status == "failed"),
            "sync_tasks_total": len(tasks),
            "sync_tasks_enabled": sum(1 for t in tasks if t.enabled),
            "sync_records_total": records_total,
            "sync_records_failed": records_failed,
            "publish_records_total": publish_total,
            "publish_records_pending_manual": publish_pending,
            "audit_logs_total": audit_total,
            "students_total": int(db.scalar(select(func.count()).select_from(User)) or 0),
            "students_new_7d": int(monitor_users.get("new_7d") or 0),
            "active_users_7d": int(monitor_users.get("active_7d") or 0),
            "crawl_tasks_total": crawl_tasks_total,
            "crawl_candidates_pending": crawl_pending,
        },
        "sources": [
            {
                "id": s.id,
                "name": s.name,
                "source_type": s.source_type,
                "last_sync_status": s.last_sync_status,
                "last_sync_at": s.last_sync_at.isoformat() if s.last_sync_at else None,
                "last_error_code": s.last_error_code,
                "last_error_message": credential_service.redact_sensitive(s.last_error_message, secrets),
                "notice": entry_service.source_notice(s),
            }
            for s in sources
        ],
        "recent_sync_failures": [sync_service.serialize_sync_record(r, secrets=secrets) for r in recent_failures],
        "monitor": {
            "generated_at": monitor_summary.get("generated_at"),
            "users": monitor_users,
            "usage": monitor_summary.get("usage") or {},
            "operations": monitor_summary.get("operations") or {},
            "config_flags": monitor_summary.get("config_flags") or {},
        },
        "llm_usage": llm_usage_payload,
        "crawl": crawl_summary,
    }


# ======================================================================================
# 知识条目管理
# ======================================================================================


def _entry_query_filter(rows: list[KnowledgeEntry], q: str | None) -> list[KnowledgeEntry]:
    """按关键词过滤知识条目（标题/摘要/学校/学院/老师/研究方向/备注/风评/了解途径）。"""

    q_norm = (q or "").strip().lower()
    if not q_norm:
        return rows
    result = []
    for row in rows:
        haystack = " ".join(
            [
                row.title or "",
                row.summary or "",
                row.content or "",
                row.school or "",
                row.college or "",
                row.teacher or "",
                " ".join(row.research_directions or []),
                row.notes or "",
                row.reputation or "",
                row.discovery_channel or "",
            ]
        ).lower()
        if q_norm in haystack:
            result.append(row)
    return result


@router.get("/knowledge-entries")
def admin_list_entries(
    admin: CurrentAdmin,
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    source_id: str | None = Query(default=None, max_length=36),
    entry_type: str | None = Query(default=None, max_length=32),
    status: str | None = Query(default=None, max_length=16),
    credibility: str | None = Query(default=None, max_length=32),
    year: int | None = Query(default=None, ge=2000, le=2100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """知识条目分页查询 `GET /api/admin/knowledge-entries`（需管理员）。

    支持关键词、来源、类型、展示状态、可信度、年份过滤；响应包含全部展示状态（含已下架），
    联系方式仅返回掩码与是否存在标记，绝不返回明文。
    """

    _ = admin
    stmt = select(KnowledgeEntry).order_by(KnowledgeEntry.updated_at.desc())
    if source_id:
        stmt = stmt.where(KnowledgeEntry.source_id == source_id)
    if entry_type:
        stmt = stmt.where(KnowledgeEntry.entry_type == entry_type)
    if status:
        stmt = stmt.where(KnowledgeEntry.display_status == status)
    if credibility:
        stmt = stmt.where(KnowledgeEntry.credibility == credibility)
    if year is not None:
        stmt = stmt.where(KnowledgeEntry.applicable_year == year)
    rows = _entry_query_filter(list(db.scalars(stmt).all()), q)
    settings = get_settings()
    visibility = settings.resolved_contact_visibility
    items = [
        entry_service.serialize_entry(row, public=False, settings=settings, visibility=visibility)
        for row in rows
    ]
    return _paginate(items, page, page_size)


@router.post("/knowledge-entries", status_code=201)
def admin_create_entry(payload: KnowledgeEntryCreateInput, admin: CurrentAdmin, db: DbSession):
    """新建手工知识条目 `POST /api/admin/knowledge-entries`（需管理员，201）。

    校验来源 URL（http/https）、年份范围与可信度枚举；`contact_info` 仅入库不返回明文；
    `fetched_at` 记为创建时间；写入审计 `knowledge_entry.create`。
    """

    source = None
    if payload.source_id:
        source = db.get(KnowledgeSource, payload.source_id)
        if source is None:
            raise AppError(404, "source_not_found", "关联的数据源不存在")
    year = _validate_year(payload.applicable_year)
    source_url = credential_service.validate_external_url(payload.source_url, "source_url") if payload.source_url else None
    source_name = payload.source_name or (source.name if source else "人工录入")
    now = utcnow()
    entry = KnowledgeEntry(
        source_id=payload.source_id,
        external_id=f"manual:{new_id()}",
        entry_type=payload.entry_type,
        title=payload.title.strip(),
        summary=payload.summary,
        content=payload.content,
        school=payload.school,
        college=payload.college,
        teacher=payload.teacher,
        research_directions=[d for d in payload.research_directions if str(d).strip()],
        assessment_result=payload.assessment_result,
        contact_info=(payload.contact_info or "").strip() or None,
        notes=payload.notes,
        reputation=payload.reputation,
        discovery_channel=payload.discovery_channel,
        extra_fields=payload.extra_fields or {},
        missing_fields=[],
        source_url=source_url,
        source_name=source_name,
        applicable_year=year,
        source_updated_at=payload.source_updated_at,
        fetched_at=now,
        credibility=payload.credibility,
        confidence_note=payload.confidence_note
        or f"人工录入条目，由管理员维护；来源：{source_name}" + (f"（{source_url}）" if source_url else ""),
        tags=[str(t).strip() for t in payload.tags if str(t).strip()],
        display_status=payload.display_status,
    )
    db.add(entry)
    db.flush()
    audit_service.write_audit(
        db,
        audit_service.ACTION_ENTRY_CREATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_entry",
        target_id=entry.id,
        detail={"title": entry.title, "entry_type": entry.entry_type, "source_name": entry.source_name},
    )
    db.commit()
    db.refresh(entry)
    return {"item": entry_service.serialize_entry(entry, public=False)}


@router.post("/knowledge-entries/import")
async def admin_import_entries(
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
    source_name: str = Form(default="知识条目导入"),
    source_url: str = Form(default=""),
    applicable_year: str = Form(default=""),
    default_credibility: str = Form(default="pending_verification"),
    mode: str = Form(default="upsert"),
):
    """导入 CSV/XLSX 知识条目信息文件 `POST /api/admin/knowledge-entries/import`（需管理员）。

    单文件限制 10MB、5000 行；首行必须为表头。字段映射复用表格归一规则，重复导入默认更新同一条目，
    也可选择跳过已有条目；整批导入写入一条脱敏审计日志。
    """

    if not file.filename:
        raise AppError(422, "missing_filename", "请选择要导入的 CSV 或 XLSX 文件")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > file_import_service.MAX_IMPORT_BYTES:
            raise AppError(413, "file_too_large", "上传文件不能超过 10MB")
        chunks.append(chunk)
    await file.close()
    return file_import_service.import_knowledge_file(
        db,
        filename=file.filename,
        data=b"".join(chunks),
        source_name=source_name,
        source_url=source_url,
        applicable_year=applicable_year,
        default_credibility=default_credibility,
        mode=mode,
        actor_id=admin.id,
        actor_username=admin.username,
    )


def _csv_download(filename: str, headers: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    """构造带 UTF-8 BOM 的 CSV 下载响应体，供运营控制台导出信息文件后编辑再导入。"""

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if value is None else value for value in row])
    return {"filename": filename, "content": "\ufeff" + buffer.getvalue(), "count": len(rows)}


@router.get("/knowledge-entries/export")
def admin_export_knowledge_entries(admin: CurrentAdmin, db: DbSession):
    """导出全部知识条目为 CSV 信息文件 `GET /api/admin/knowledge-entries/export`（需管理员）。"""

    _ = admin
    rows = list(
        db.scalars(
            select(KnowledgeEntry)
            .where(KnowledgeEntry.deleted_at.is_(None))
            .order_by(KnowledgeEntry.updated_at.desc(), KnowledgeEntry.created_at.desc())
        ).all()
    )
    headers = ["记录ID", "标题", "摘要", "正文", "来源名称", "来源链接", "适用年份", "来源更新时间", "展示状态"]
    data_rows = [
        [
            row.external_id,
            row.title,
            row.summary or "",
            row.content or "",
            row.source_name or "",
            row.source_url or "",
            row.applicable_year,
            row.source_updated_at or "",
            row.display_status,
        ]
        for row in rows
    ]
    return _csv_download(f"knowledge_entries_{utcnow().strftime('%Y%m%d')}.csv", headers, data_rows)


@router.get("/knowledge-entries/{entry_id}")
def admin_get_entry(entry_id: str, admin: CurrentAdmin, db: DbSession):
    """知识条目详情 `GET /api/admin/knowledge-entries/{id}`（需管理员，含隐藏/下架条目，不存在 404）。"""

    _ = admin
    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise AppError(404, "entry_not_found", "知识条目不存在")
    return {"item": entry_service.serialize_entry(entry, public=False)}


@router.patch("/knowledge-entries/{entry_id}")
def admin_update_entry(entry_id: str, payload: KnowledgeEntryUpdateInput, admin: CurrentAdmin, db: DbSession):
    """编辑知识条目 `PATCH /api/admin/knowledge-entries/{id}`（需管理员）。

    可编辑标题、归一字段、来源、适用年份、可信度与展示状态；`contact_info` 留空表示不修改原值，
    传入新值时覆盖并仍不在响应回显明文；写入审计 `knowledge_entry.update`。
    """

    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise AppError(404, "entry_not_found", "知识条目不存在")
    data = payload.model_dump(exclude_unset=True)
    changed: list[str] = []
    if "source_id" in data:
        if data["source_id"]:
            source = db.get(KnowledgeSource, data["source_id"])
            if source is None:
                raise AppError(404, "source_not_found", "关联的数据源不存在")
        entry.source_id = data["source_id"] or None
        changed.append("source_id")
    if "source_url" in data:
        entry.source_url = (
            credential_service.validate_external_url(data["source_url"], "source_url") if data["source_url"] else None
        )
        changed.append("source_url")
    if "applicable_year" in data:
        entry.applicable_year = _validate_year(data["applicable_year"])
        changed.append("applicable_year")
    if "contact_info" in data:
        value = (data["contact_info"] or "").strip()
        # 编辑表单留空表示不修改；如需清空请在控制台显式提交 clear 语义的值，这里保持最小意外
        if value:
            entry.contact_info = value
            changed.append("contact_info")
    simple_fields = [
        "title",
        "entry_type",
        "summary",
        "content",
        "school",
        "college",
        "teacher",
        "assessment_result",
        "notes",
        "reputation",
        "discovery_channel",
        "source_name",
        "source_updated_at",
        "credibility",
        "confidence_note",
        "display_status",
    ]
    for field_name in simple_fields:
        if field_name in data:
            value = data[field_name]
            if field_name == "title" and not str(value or "").strip():
                raise AppError(422, "validation_error", "标题不能为空")
            setattr(entry, field_name, value)
            changed.append(field_name)
    if "research_directions" in data:
        entry.research_directions = [str(d).strip() for d in (data["research_directions"] or []) if str(d).strip()]
        changed.append("research_directions")
    if "tags" in data:
        entry.tags = [str(t).strip() for t in (data["tags"] or []) if str(t).strip()]
        changed.append("tags")
    if "extra_fields" in data:
        entry.extra_fields = data["extra_fields"] or {}
        changed.append("extra_fields")
    entry.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_ENTRY_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_entry",
        target_id=entry.id,
        detail={"title": entry.title, "changed": changed, "display_status": entry.display_status},
    )
    db.commit()
    db.refresh(entry)
    return {"item": entry_service.serialize_entry(entry, public=False)}


@router.delete("/knowledge-entries/{entry_id}")
def admin_delete_entry(entry_id: str, admin: CurrentAdmin, db: DbSession):
    """软下架知识条目 `DELETE /api/admin/knowledge-entries/{id}`（需管理员）。

    不物理删除，仅置 `display_status=offline` 与 `deleted_at`，保留来源缓存历史；公开接口不再返回该条目；
    写入审计 `knowledge_entry.delete`。
    """

    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise AppError(404, "entry_not_found", "知识条目不存在")
    entry.display_status = "offline"
    entry.deleted_at = utcnow()
    entry.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_ENTRY_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_entry",
        target_id=entry.id,
        detail={"title": entry.title, "soft_delete": True},
    )
    db.commit()
    return {"ok": True, "id": entry.id, "display_status": "offline"}


# ======================================================================================
# 精选链接管理
# ======================================================================================


@router.get("/curated-links")
@router.get("/reviews")
def admin_list_links(
    admin: CurrentAdmin,
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    status: str | None = Query(default=None, max_length=16),
    credibility: str | None = Query(default=None, max_length=32),
    access_status: str | None = Query(default=None, max_length=24),
    year: int | None = Query(default=None, ge=2000, le=2100),
    tag: str | None = Query(default=None, max_length=64),
    source: str | None = Query(default=None, max_length=64),
    batch_id: str | None = Query(default=None, max_length=36),
    entry_kind: str | None = Query(default=None, max_length=32),
    unmatched: int = Query(default=0, ge=0, le=1),
    match_status: str | None = Query(default=None, max_length=32),
    origin: Literal["student", "admin"] | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """私人评价链接分页查询 `GET /api/admin/curated-links`（需管理员，含隐藏/下架链接）。"""

    _ = admin
    stmt = select(CuratedLink).order_by(CuratedLink.updated_at.desc())
    if status:
        stmt = stmt.where(CuratedLink.display_status == status)
    if credibility:
        stmt = stmt.where(CuratedLink.credibility == credibility)
    if access_status:
        stmt = stmt.where(CuratedLink.access_status == access_status)
    if year is not None:
        stmt = stmt.where(CuratedLink.applicable_year == year)
    if source:
        stmt = stmt.where(CuratedLink.source_name == source)
    if batch_id:
        stmt = stmt.where(CuratedLink.import_batch_id == batch_id)
    if origin == "student":
        stmt = stmt.where(CuratedLink.created_by.like("student:%"))
    elif origin == "admin":
        # “非学生提交”也包含早期没有 created_by 的内置/历史记录，避免 NULL 被 SQL 排除。
        stmt = stmt.where(
            or_(CuratedLink.created_by.is_(None), ~CuratedLink.created_by.like("student:%"))
        )
    if entry_kind:
        stmt = stmt.where(CuratedLink.entry_kind == entry_kind)
    rows = list(db.scalars(stmt).all())
    q_norm = (q or "").strip().lower()
    tag_norm = (tag or "").strip().lower()
    match_status_norm = (match_status or "").strip().lower()
    review_mapping = mentor_review_service.build_review_mapping(db) if any(
        (getattr(row, "entry_kind", None) or "link") == "teacher_review" for row in rows
    ) else None
    filtered = []
    for row in rows:
        if tag_norm and tag_norm not in [str(t).lower() for t in (row.tags or [])]:
            continue
        if q_norm:
            review_payload = getattr(row, "review_payload", None)
            payload_text = " ".join(
                str(value) for value in (review_payload or {}).values()
            ) if isinstance(review_payload, dict) else str(review_payload or "")
            haystack = " ".join([
                row.title, row.url, row.source_name, row.source_note or "", row.note or "",
                row.created_by or "", row.updated_by or "",
                row.school or "", row.college or "", row.teacher or "", row.direction or "", row.degree or "",
                getattr(row, "homepage_url", "") or "",
                payload_text,
            ]).lower()
            if q_norm not in haystack:
                continue
        resolved = review_mapping.resolved.get(row.id) if review_mapping is not None else None
        effective_mentor_id = resolved.get("mentor_id") if resolved else getattr(row, "mentor_id", None)
        if unmatched or match_status_norm:
            if (getattr(row, "entry_kind", None) or "link") != "teacher_review":
                continue
            if unmatched or match_status_norm == "unmatched":
                if effective_mentor_id:
                    continue
            elif match_status_norm == "matched":
                if not effective_mentor_id:
                    continue
        serialized = curated_link_service.serialize_link(row, include_internal=True)
        if (getattr(row, "entry_kind", None) or "link") == "teacher_review":
            serialized["mentor_id"] = effective_mentor_id
            serialized["match_status"] = resolved.get("status") if resolved else ("matched" if effective_mentor_id else "unmatched")
        filtered.append(serialized)
    return _paginate(filtered, page, page_size)


@router.post("/curated-links", status_code=201)
@router.post("/reviews", status_code=201)
def admin_create_link(payload: CuratedLinkCreateInput, admin: CurrentAdmin, db: DbSession):
    """新建精选链接 `POST /api/admin/curated-links`（需管理员，201）。

    校验 URL（仅 http/https）、适用年份或更新日期至少一项、可信度与访问状态枚举；写入审计 `curated_link.create`。
    """

    data = curated_link_service.validate_link_payload(payload.model_dump(), partial=False)
    existing = db.scalar(select(CuratedLink).where(CuratedLink.url == data["url"]))
    if existing is not None:
        raise AppError(409, "url_exists", "该 URL 已存在于精选链接库中")
    if data.get("entry_kind") == "teacher_review":
        target = mentor_review_service.resolve_or_create_mentor_for_review(
            db,
            school=data.get("school") or "",
            teacher=data.get("teacher") or "",
            college=data.get("college") or "",
            requested_mentor_id=data.get("mentor_id"),
            teacher_title=data.get("teacher_title") or "",
            direction=data.get("direction") or "",
            public_contact=data.get("public_contact") or "",
        )
        data["mentor_id"] = target.get("mentor_id")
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
        entry_kind=data.get("entry_kind", "link"),
        builtin_key=None,
        homepage_url=data.get("homepage_url"),
        public_contact=data.get("public_contact"),
        manual_override=True,
        review_payload=data.get("review_payload", {}),
        mentor_id=data.get("mentor_id"),
        created_by=admin.username,
        updated_by=admin.username,
    )
    db.add(link)
    db.flush()
    audit_service.write_audit(
        db,
        audit_service.ACTION_LINK_CREATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="curated_link",
        target_id=link.id,
        detail={"title": link.title, "url": link.url, "access_status": link.access_status},
    )
    db.commit()
    db.refresh(link)
    return {"item": curated_link_service.serialize_link(link, include_internal=True)}


@router.get("/reviews/sync-info")
@router.get("/curated-links/sync-info")
def admin_review_sync_info(admin: CurrentAdmin):
    """内置评价数据文件只读同步信息 `GET /api/admin/reviews/sync-info`（不返回条目正文）。"""

    _ = admin
    return curated_link_service.review_sync_info()


@router.get("/curated-links/export")
@router.get("/reviews/export")
def admin_export_curated_links(
    admin: CurrentAdmin,
    db: DbSession,
    entry_kind: str | None = Query(default=None, max_length=32),
):
    """导出导师评价/院校节奏为 CSV 信息文件 `GET /api/admin/reviews/export`（需管理员，可选 entry_kind 过滤）。"""

    _ = admin
    stmt = select(CuratedLink).order_by(CuratedLink.entry_kind.asc(), CuratedLink.updated_at.desc())
    if entry_kind:
        stmt = stmt.where(CuratedLink.entry_kind == entry_kind)
    rows = list(db.scalars(stmt).all())
    kind_labels = {"teacher_review": "导师评价", "department_com": "院校评价", "link": "链接"}
    headers = [
        "评价类型", "标题", "学校", "学院", "导师", "title（人才帽子等）", "研究方向",
        "联系方式", "风评", "强弱com", "备注", "链接", "来源名称", "更新日期", "展示状态",
    ]
    data_rows = []
    for row in rows:
        payload = curated_link_service.public_review_payload(getattr(row, "entry_kind", None) or "link", getattr(row, "review_payload", None))
        url = row.url if str(row.url or "").startswith(("http://", "https://")) else ""
        data_rows.append([
            kind_labels.get(getattr(row, "entry_kind", None) or "link", "链接"),
            row.title,
            row.school or "",
            row.college or "",
            row.teacher or "",
            payload.get("title") or "",
            row.direction or "",
            row.public_contact or "",
            payload.get("风评") or "",
            payload.get("强弱com") or "",
            row.note or "",
            url,
            row.source_name or "",
            row.updated_date or "",
            row.display_status,
        ])
    return _csv_download(f"teacher_reviews_{utcnow().strftime('%Y%m%d')}.csv", headers, data_rows)


@router.get("/curated-links/{link_id}")
@router.get("/reviews/{link_id}")
def admin_get_link(link_id: str, admin: CurrentAdmin, db: DbSession):
    """精选链接详情 `GET /api/admin/curated-links/{id}`（需管理员，不存在 404）。"""

    _ = admin
    link = db.get(CuratedLink, link_id)
    if link is None:
        raise AppError(404, "curated_link_not_found", "精选链接不存在")
    return {"item": curated_link_service.serialize_link(link, include_internal=True)}


@router.patch("/curated-links/{link_id}")
@router.patch("/reviews/{link_id}")
def admin_update_link(link_id: str, payload: CuratedLinkUpdateInput, admin: CurrentAdmin, db: DbSession):
    """编辑精选链接 `PATCH /api/admin/curated-links/{id}`（需管理员）。

    仅更新传入字段并做完整校验（URL 唯一、年份/更新日期至少一项、枚举合法）；写入审计 `curated_link.update`。
    """

    link = db.get(CuratedLink, link_id)
    if link is None:
        raise AppError(404, "curated_link_not_found", "精选链接不存在")
    raw = payload.model_dump(exclude_unset=True)
    data = curated_link_service.validate_link_payload(raw, existing=link, partial=True)
    if "mentor_id" in raw:
        requested_mentor_id = data.get("mentor_id")
        if requested_mentor_id:
            index = mentor_review_service.MentorIndex.from_db(db)
            if requested_mentor_id not in index.by_id:
                raise AppError(422, "mentor_not_found", "指定的导师不存在或已下架")
        data["mentor_id"] = requested_mentor_id
    elif (getattr(link, "entry_kind", None) or "link") == "teacher_review" and not getattr(link, "mentor_id", None):
        # 未显式传入 mentor_id 且原记录未绑定时，按最终身份字段自动匹配一次
        target = mentor_review_service.resolve_or_create_mentor_for_review(
            db,
            school=data.get("school", link.school) or "",
            teacher=data.get("teacher", link.teacher) or "",
            college=data.get("college", link.college) or "",
            teacher_title=data.get("teacher_title", "") or "",
            direction=data.get("direction", link.direction) or "",
            public_contact=data.get("public_contact", link.public_contact) or "",
        )
        if target.get("mentor_id"):
            data["mentor_id"] = target["mentor_id"]
    if "url" in data and data["url"] != link.url:
        duplicate = db.scalar(select(CuratedLink).where(CuratedLink.url == data["url"], CuratedLink.id != link.id))
        if duplicate is not None:
            raise AppError(409, "url_exists", "该 URL 已存在于精选链接库中")
    # teacher_title 属于 review_payload.title，不是 CuratedLink 列
    data_for_link = {key: value for key, value in data.items() if key != "teacher_title"}
    for key, value in data_for_link.items():
        setattr(link, key, value)
    link.manual_override = True
    link.updated_by = admin.username
    link.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_LINK_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="curated_link",
        target_id=link.id,
        detail={"title": link.title, "changed": list(data.keys()), "display_status": link.display_status},
    )
    db.commit()
    db.refresh(link)
    return {"item": curated_link_service.serialize_link(link, include_internal=True)}


@router.delete("/curated-links/{link_id}")
@router.delete("/reviews/{link_id}")
def admin_delete_link(link_id: str, admin: CurrentAdmin, db: DbSession):
    """软下架精选链接 `DELETE /api/admin/curated-links/{id}`（需管理员）：置 offline，不物理删除；写审计。"""

    link = db.get(CuratedLink, link_id)
    if link is None:
        raise AppError(404, "curated_link_not_found", "精选链接不存在")
    link.display_status = "offline"
    link.manual_override = True
    link.updated_by = admin.username
    link.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_LINK_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="curated_link",
        target_id=link.id,
        detail={"title": link.title, "soft_delete": True},
    )
    db.commit()
    return {"ok": True, "id": link.id, "display_status": "offline"}


@router.post("/curated-links/import")
@router.post("/reviews/import")
async def admin_import_private_review_links(
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
    source_name: str = Form(default="导师评价导入"),
    source_url: str = Form(default=""),
    applicable_year: str = Form(default=""),
    default_credibility: str = Form(default="pending_verification"),
    mode: str = Form(default="upsert"),
):
    """导入私人评价链接 CSV/XLSX `POST /api/admin/curated-links/import`（需管理员）。"""

    if not file.filename:
        raise AppError(422, "missing_filename", "请选择要导入的 CSV 或 XLSX 文件")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > file_import_service.MAX_IMPORT_BYTES:
            raise AppError(413, "file_too_large", "上传文件不能超过 10MB")
        chunks.append(chunk)
    await file.close()
    return curated_link_service.import_private_review_links(
        db,
        filename=file.filename,
        data=b"".join(chunks),
        source_name=source_name,
        source_url=source_url,
        applicable_year=applicable_year,
        default_credibility=default_credibility,
        mode=mode,
        actor_id=admin.id,
        actor_username=admin.username,
    )


@router.post("/private-review-links/import")
async def admin_import_private_review_links_alias(
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
    source_name: str = Form(default="导师评价导入"),
    source_url: str = Form(default=""),
    applicable_year: str = Form(default=""),
    default_credibility: str = Form(default="pending_verification"),
    mode: str = Form(default="upsert"),
):
    """私人评价链接导入兼容路径 `POST /api/admin/private-review-links/import`。"""

    return await admin_import_private_review_links(
        admin, db, file, source_name, source_url, applicable_year, default_credibility, mode
    )


@router.post("/curated-links/import-batches/{batch_id}/offline")
@router.post("/reviews/import-batches/{batch_id}/offline")
def admin_offline_private_review_batch(batch_id: str, admin: CurrentAdmin, db: DbSession):
    """按导入批次软下架私人评价链接 `POST /api/admin/curated-links/import-batches/{batch_id}/offline`。"""

    count = curated_link_service.offline_import_batch(db, batch_id, offline=True, actor_username=admin.username)
    audit_service.write_audit(
        db,
        audit_service.ACTION_PRIVATE_REVIEW_LINK_BATCH_OFFLINE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="private_review_link_batch",
        target_id=batch_id,
        detail={"offline_count": count},
    )
    db.commit()
    return {"ok": True, "batch_id": batch_id, "offline_count": count}


@router.post("/mentors/import")
async def admin_import_mentors(
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
    source_name: str = Form(default="导师表导入"),
    source_url: str = Form(default=""),
    applicable_year: str = Form(default=""),
    default_credibility: str = Form(default="pending_verification"),
    mode: str = Form(default="upsert"),
):
    """导入导师表 CSV/XLSX `POST /api/admin/mentors/import`（需管理员，与既有导师合并且不删除既有条目）。"""

    if not file.filename:
        raise AppError(422, "missing_filename", "请选择要导入的 CSV 或 XLSX 文件")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > file_import_service.MAX_IMPORT_BYTES:
            raise AppError(413, "file_too_large", "上传文件不能超过 10MB")
        chunks.append(chunk)
    await file.close()
    return mentor_import_service.import_mentors_file(
        db,
        filename=file.filename,
        data=b"".join(chunks),
        source_name=source_name,
        source_url=source_url,
        applicable_year=applicable_year,
        default_credibility=default_credibility,
        mode=mode,
        actor_id=admin.id,
        actor_username=admin.username,
    )


@router.post("/mentors/import-batches/{batch_id}/offline")
def admin_offline_mentor_batch(batch_id: str, admin: CurrentAdmin, db: DbSession):
    """按导入批次软下架导师导入记录 `POST /api/admin/mentors/import-batches/{batch_id}/offline`。"""

    count = mentor_import_service.offline_import_batch(db, batch_id, offline=True)
    audit_service.write_audit(
        db,
        audit_service.ACTION_MENTOR_IMPORT_OFFLINE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="mentor_import_batch",
        target_id=batch_id,
        detail={"offline_count": count},
    )
    db.commit()
    return {"ok": True, "batch_id": batch_id, "offline_count": count}


@router.get("/import-records")
def admin_list_import_records(
    admin: CurrentAdmin,
    db: DbSession,
    kind: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
):
    """最近导入记录 `GET /api/admin/import-records`：读取脱敏审计中的导入批次摘要（不含行内容/联系方式）。"""

    _ = admin
    actions = [audit_service.ACTION_MENTOR_IMPORT, audit_service.ACTION_PRIVATE_REVIEW_LINK_IMPORT]
    if kind == "mentor":
        actions = [audit_service.ACTION_MENTOR_IMPORT]
    elif kind in {"private_review", "curated_link"}:
        actions = [audit_service.ACTION_PRIVATE_REVIEW_LINK_IMPORT]
    rows = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.action.in_(actions))
            .order_by(AuditLog.created_at.desc())
            .limit(limit)
        ).all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "kind": "mentor" if row.action == audit_service.ACTION_MENTOR_IMPORT else "private_review",
                "action": row.action,
                "actor_username": row.actor_username,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "detail": row.detail or {},
            }
            for row in rows
        ],
        "total": len(rows),
    }


# ======================================================================================
# 数据源管理与同步触发
# ======================================================================================


def _validate_source_url(source_type: str, url: str) -> str:
    """校验数据源 URL：飞书自动同步已下线，拒绝新建/修改飞书源；非手工源必须是 http/https。"""

    if source_type in {"feishu_bitable", "feishu_doc"}:
        raise AppError(
            410,
            "feishu_sync_retired",
            "飞书自动同步已下线，请使用一次性导入程序导入导出文件；历史数据已保留",
        )
    if source_type == "manual":
        clean = (url or "").strip()
        return clean
    clean = credential_service.validate_external_url(url, "url")
    if source_type == "feishu_bitable":
        try:
            feishu_service.parse_bitable_app_token(clean)
        except FeishuError as exc:
            raise AppError(422, "invalid_url", "飞书多维表格链接需包含 /base/<app_token>") from exc
    elif source_type == "feishu_doc":
        try:
            feishu_service.parse_docx_document_id(clean)
        except FeishuError as exc:
            raise AppError(422, "invalid_url", "飞书文档链接需包含 /docx/<document_id>") from exc
    return clean


def _default_env_keys(source_type: str) -> list[str]:
    """根据数据源类型返回凭证环境变量名称列表（仅名称，不含值）。"""

    status = credential_service.credential_status(source_type)
    return list(status.get("env_keys") or [])


@router.get("/sources")
def admin_list_sources(
    admin: CurrentAdmin,
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """数据源列表 `GET /api/admin/sources`（需管理员）：含凭证配置状态（无明文）与最近同步信息。"""

    _ = admin
    rows = list(db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at.asc())).all())
    q_norm = (q or "").strip().lower()
    if q_norm:
        rows = [r for r in rows if q_norm in " ".join([r.name, r.source_type, r.url]).lower()]
    secrets = credential_service.active_secret_values()
    items = [sync_service.serialize_source(row, secrets=secrets) for row in rows]
    return _paginate(items, page, page_size)


@router.post("/sources", status_code=201)
def admin_create_source(payload: SourceCreateInput, admin: CurrentAdmin, db: DbSession):
    """新建数据源 `POST /api/admin/sources`（需管理员，201）。

    `config` 经敏感键拦截白名单校验（含 password/token/cookie 等键返回 422 `secret_field_not_allowed`）；
    自动登记默认同步任务；响应仅返回凭证配置状态；写入审计 `source.create`。
    """

    url = _validate_source_url(payload.source_type, payload.url)
    config = credential_service.sanitize_config(payload.config)
    year = _validate_year(payload.applicable_year)
    settings = get_settings()
    interval = payload.interval_minutes or settings.resolved_default_interval_minutes
    source = KnowledgeSource(
        name=payload.name.strip(),
        source_type=payload.source_type,
        url=url,
        config=config,
        credential_env_keys=_default_env_keys(payload.source_type),
        enabled=payload.enabled,
        display_status=payload.display_status,
        sync_enabled=payload.sync_enabled,
        interval_minutes=interval,
        applicable_year=year,
        default_credibility=payload.default_credibility,
    )
    db.add(source)
    db.flush()
    now = utcnow()
    trigger_mode = "scheduled" if payload.sync_enabled else "manual"
    task = SyncTask(
        source_id=source.id,
        name=f"{source.name} 默认同步任务",
        enabled=True,
        trigger_mode=trigger_mode,
        interval_minutes=interval,
        next_run_at=(now + timedelta(minutes=interval)) if trigger_mode == "scheduled" else None,
    )
    db.add(task)
    audit_service.write_audit(
        db,
        audit_service.ACTION_SOURCE_CREATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={"name": source.name, "source_type": source.source_type, "url": source.url},
    )
    db.commit()
    db.refresh(source)
    return {"item": sync_service.serialize_source(source)}


@router.get("/sources/{source_id}")
def admin_get_source(source_id: str, admin: CurrentAdmin, db: DbSession):
    """数据源详情 `GET /api/admin/sources/{id}`（需管理员，不存在 404）。"""

    _ = admin
    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    return {"item": sync_service.serialize_source(source)}


@router.patch("/sources/{source_id}")
def admin_update_source(source_id: str, payload: SourceUpdateInput, admin: CurrentAdmin, db: DbSession):
    """编辑数据源 `PATCH /api/admin/sources/{id}`（需管理员）。

    可改名称/类型/URL/非敏感 config/启用/展示状态/同步开关与间隔/适用年份/默认可信度；
    `config` 含敏感键返回 422 `secret_field_not_allowed`；响应只返回凭证是否已配置与变量名；写审计。
    """

    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    if source.source_type in {"feishu_bitable", "feishu_doc"}:
        raise AppError(
            410,
            "feishu_sync_retired",
            "飞书自动同步已下线，历史飞书数据源仅可查看；历史数据已保留",
        )
    data = payload.model_dump(exclude_unset=True)
    changed: list[str] = []
    new_type = data.get("source_type", source.source_type)
    if "source_type" in data or "url" in data:
        new_url = data.get("url", source.url)
        source.source_type = new_type
        source.url = _validate_source_url(new_type, new_url)
        changed.extend([k for k in ("source_type", "url") if k in data])
    if "config" in data:
        source.config = credential_service.sanitize_config(data["config"] or {})
        changed.append("config")
    if "name" in data:
        source.name = str(data["name"]).strip()
        changed.append("name")
    if "enabled" in data:
        source.enabled = bool(data["enabled"])
        changed.append("enabled")
    if "display_status" in data:
        source.display_status = data["display_status"]
        changed.append("display_status")
    if "sync_enabled" in data:
        source.sync_enabled = bool(data["sync_enabled"])
        changed.append("sync_enabled")
    if "interval_minutes" in data and data["interval_minutes"] is not None:
        source.interval_minutes = int(data["interval_minutes"])
        changed.append("interval_minutes")
    if "applicable_year" in data:
        source.applicable_year = _validate_year(data["applicable_year"])
        changed.append("applicable_year")
    if "default_credibility" in data and data["default_credibility"] is not None:
        source.default_credibility = data["default_credibility"]
        changed.append("default_credibility")
    source.credential_env_keys = _default_env_keys(source.source_type)
    source.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_SOURCE_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={"name": source.name, "changed": changed},
    )
    db.commit()
    db.refresh(source)
    return {"item": sync_service.serialize_source(source)}


@router.delete("/sources/{source_id}")
def admin_delete_source(source_id: str, admin: CurrentAdmin, db: DbSession):
    """停用并下架数据源 `DELETE /api/admin/sources/{id}`（需管理员）。

    不删除数据源与条目历史：置 `enabled=false`、`display_status=offline`、`sync_enabled=false`，
    停用关联同步任务并将该数据源当前可见条目标记为 offline；写入审计 `source.delete`。
    """

    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    source.enabled = False
    source.sync_enabled = False
    source.display_status = "offline"
    source.updated_at = utcnow()
    tasks = db.scalars(select(SyncTask).where(SyncTask.source_id == source.id)).all()
    for task in tasks:
        task.enabled = False
        task.updated_at = utcnow()
    entries = db.scalars(
        select(KnowledgeEntry).where(
            KnowledgeEntry.source_id == source.id, KnowledgeEntry.display_status == "visible"
        )
    ).all()
    for entry in entries:
        entry.display_status = "offline"
        entry.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_SOURCE_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={"name": source.name, "offline_entries": len(entries), "soft_delete": True},
    )
    db.commit()
    return {"ok": True, "id": source.id, "offline_entries": len(entries)}


@router.post("/sources/{source_id}/refresh", status_code=202)
def admin_start_daoshipingjia_refresh(
    source_id: str, admin: CurrentAdmin, db: DbSession, background_tasks: BackgroundTasks
):
    """启动导师评价网“一键拉取/更新”后台任务（202），返回可轮询的任务进度。"""

    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    if source.source_type != daoshipingjia_sync_service.SOURCE_TYPE:
        raise AppError(400, "source_type_not_supported", "该接口仅支持导师评价网数据源")
    job = daoshipingjia_sync_service.start_refresh(
        source,
        admin_id=admin.id,
        admin_username=admin.username,
        background_tasks=background_tasks,
    )
    audit_service.write_audit(
        db,
        audit_service.ACTION_SOURCE_SYNC,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={"job_id": job["job_id"], "status": "started", "mode": "daoshipingjia_refresh"},
    )
    db.commit()
    return {"job": job, "record": None}


@router.get("/sources/{source_id}/refresh/latest")
def admin_get_daoshipingjia_refresh(source_id: str, admin: CurrentAdmin, db: DbSession):
    """返回导师评价网数据源最近一次（优先进行中）任务进度与数据集概况。"""

    _ = admin
    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    if source.source_type != daoshipingjia_sync_service.SOURCE_TYPE:
        raise AppError(400, "source_type_not_supported", "该接口仅支持导师评价网数据源")
    return {
        "job": daoshipingjia_sync_service.latest_job_with_fallback(db, source.id),
        "dataset": daoshipingjia_sync_service.dataset_preview(),
        "credential_status": credential_service.credential_status(source.source_type),
    }


@router.post("/sources/{source_id}/sync")
def admin_sync_source(source_id: str, admin: CurrentAdmin, db: DbSession):
    """手动触发数据源同步 `POST /api/admin/sources/{id}/sync`（需管理员，200）。

    同一数据源同步进行中返回 409 `sync_in_progress`；否则执行并返回同步记录
    （含状态、条目计数、摘要、错误码/脱敏错误、可重试性与人工处理提示）；
    失败时保留上次缓存数据并写审计 `source.sync`。
    """

    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    if source.source_type in {"feishu_bitable", "feishu_doc"}:
        raise AppError(
            410,
            "feishu_sync_retired",
            "飞书自动同步已下线，请使用一次性导入程序导入导出文件；历史数据已保留",
        )
    record = sync_service.sync_source(db, source.id, trigger_type="manual", operator_admin_id=admin.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_SOURCE_SYNC,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={
            "record_id": record.id,
            "status": record.status,
            "summary": record.summary,
            "error_code": record.error_code,
        },
    )
    db.commit()
    return {"record": sync_service.serialize_sync_record(record)}


# ======================================================================================
# 同步任务与同步记录
# ======================================================================================


def _serialize_task(
    db: Session, task: SyncTask, *, source_map: dict[str, KnowledgeSource] | None = None
) -> dict[str, Any]:
    """序列化同步任务（附带数据源名称，便于控制台列表展示）；列表场景可传入预取的 source_map 避免 N+1 查询。"""

    if source_map is not None:
        source = source_map.get(task.source_id)
    else:
        source = db.get(KnowledgeSource, task.source_id)
    return {
        "id": task.id,
        "source_id": task.source_id,
        "source_name": source.name if source else None,
        "source_type": source.source_type if source else None,
        "name": task.name,
        "enabled": task.enabled,
        "trigger_mode": task.trigger_mode,
        "interval_minutes": task.interval_minutes,
        "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
        "last_status": task.last_status,
        "next_run_at": task.next_run_at.isoformat() if task.next_run_at else None,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


@router.get("/sync-tasks")
def admin_list_tasks(
    admin: CurrentAdmin,
    db: DbSession,
    source_id: str | None = Query(default=None, max_length=36),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """同步任务列表 `GET /api/admin/sync-tasks`（需管理员）。"""

    _ = admin
    stmt = select(SyncTask).order_by(SyncTask.created_at.asc())
    if source_id:
        stmt = stmt.where(SyncTask.source_id == source_id)
    rows = db.scalars(stmt).all()
    source_ids = {task.source_id for task in rows if task.source_id}
    source_map = (
        {
            source.id: source
            for source in db.scalars(select(KnowledgeSource).where(KnowledgeSource.id.in_(source_ids))).all()
        }
        if source_ids
        else {}
    )
    items = [_serialize_task(db, task, source_map=source_map) for task in rows]
    return _paginate(items, page, page_size)


@router.post("/sync-tasks", status_code=201)
def admin_create_task(payload: SyncTaskCreateInput, admin: CurrentAdmin, db: DbSession):
    """新建同步任务 `POST /api/admin/sync-tasks`（需管理员，201）。

    `trigger_mode=manual` 仅手动触发；`trigger_mode=scheduled` 且 enabled 时由后台调度器按间隔运行
    （需 `SYNC_SCHEDULER_ENABLED=true`）；间隔最小 5 分钟；写入审计 `sync_task.create`。
    """

    source = db.get(KnowledgeSource, payload.source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    settings = get_settings()
    interval = payload.interval_minutes or settings.resolved_default_interval_minutes
    now = utcnow()
    task = SyncTask(
        source_id=source.id,
        name=(payload.name or f"{source.name} 同步任务").strip()[:128],
        enabled=payload.enabled,
        trigger_mode=payload.trigger_mode,
        interval_minutes=interval,
        next_run_at=(now + timedelta(minutes=interval)) if payload.trigger_mode == "scheduled" and payload.enabled else None,
    )
    db.add(task)
    db.flush()
    audit_service.write_audit(
        db,
        audit_service.ACTION_TASK_CREATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="sync_task",
        target_id=task.id,
        detail={"source_id": source.id, "trigger_mode": task.trigger_mode, "interval_minutes": interval},
    )
    db.commit()
    db.refresh(task)
    return {"item": _serialize_task(db, task)}


@router.get("/sync-tasks/{task_id}")
def admin_get_task(task_id: str, admin: CurrentAdmin, db: DbSession):
    """同步任务详情 `GET /api/admin/sync-tasks/{id}`（需管理员，不存在 404）。"""

    _ = admin
    task = db.get(SyncTask, task_id)
    if task is None:
        raise AppError(404, "sync_task_not_found", "同步任务不存在")
    return {"item": _serialize_task(db, task)}


@router.patch("/sync-tasks/{task_id}")
def admin_update_task(task_id: str, payload: SyncTaskUpdateInput, admin: CurrentAdmin, db: DbSession):
    """编辑同步任务 `PATCH /api/admin/sync-tasks/{id}`（需管理员）：启用状态、触发方式与间隔（>=5 分钟）。

    切换为定时且启用时重算 `next_run_at`；写入审计 `sync_task.update`。
    """

    task = db.get(SyncTask, task_id)
    if task is None:
        raise AppError(404, "sync_task_not_found", "同步任务不存在")
    data = payload.model_dump(exclude_unset=True)
    changed: list[str] = []
    for key in ("name", "enabled", "trigger_mode", "interval_minutes"):
        if key in data and data[key] is not None:
            setattr(task, key, data[key])
            changed.append(key)
    task.interval_minutes = max(5, int(task.interval_minutes or 5))
    if task.enabled and task.trigger_mode == "scheduled":
        if "trigger_mode" in changed or "enabled" in changed or "interval_minutes" in changed or task.next_run_at is None:
            task.next_run_at = utcnow() + timedelta(minutes=task.interval_minutes)
    else:
        task.next_run_at = None
    task.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_TASK_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="sync_task",
        target_id=task.id,
        detail={"changed": changed, "enabled": task.enabled, "trigger_mode": task.trigger_mode},
    )
    db.commit()
    db.refresh(task)
    return {"item": _serialize_task(db, task)}


@router.delete("/sync-tasks/{task_id}")
def admin_delete_task(task_id: str, admin: CurrentAdmin, db: DbSession):
    """删除同步任务 `DELETE /api/admin/sync-tasks/{id}`（需管理员）：删除任务配置，保留历史同步记录；写审计。"""

    task = db.get(SyncTask, task_id)
    if task is None:
        raise AppError(404, "sync_task_not_found", "同步任务不存在")
    target_id = task.id
    task_name = task.name
    db.delete(task)
    audit_service.write_audit(
        db,
        audit_service.ACTION_TASK_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="sync_task",
        target_id=target_id,
        detail={"name": task_name},
    )
    db.commit()
    return {"ok": True, "id": target_id}


@router.post("/sync-tasks/{task_id}/run")
def admin_run_task(task_id: str, admin: CurrentAdmin, db: DbSession):
    """立即运行同步任务 `POST /api/admin/sync-tasks/{id}/run`（需管理员，200）。

    以关联数据源执行同步并返回同步记录；数据源正在同步返回 409 `sync_in_progress`；写审计 `sync_task.run`。
    """

    task = db.get(SyncTask, task_id)
    if task is None:
        raise AppError(404, "sync_task_not_found", "同步任务不存在")
    record = sync_service.sync_source(
        db, task.source_id, trigger_type="manual", operator_admin_id=admin.id, task_id=task.id
    )
    audit_service.write_audit(
        db,
        audit_service.ACTION_TASK_RUN,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="sync_task",
        target_id=task.id,
        detail={"record_id": record.id, "status": record.status, "summary": record.summary},
    )
    db.commit()
    return {"record": sync_service.serialize_sync_record(record)}


@router.get("/sync-records")
def admin_list_sync_records(
    admin: CurrentAdmin,
    db: DbSession,
    source_id: str | None = Query(default=None, max_length=36),
    task_id: str | None = Query(default=None, max_length=36),
    status: str | None = Query(default=None, max_length=16),
    trigger_type: str | None = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """同步记录分页查询 `GET /api/admin/sync-records`（需管理员）：含时间、来源、摘要、失败原因与人工提示。"""

    _ = admin
    stmt = select(SyncRecord).order_by(SyncRecord.started_at.desc())
    if source_id:
        stmt = stmt.where(SyncRecord.source_id == source_id)
    if task_id:
        stmt = stmt.where(SyncRecord.task_id == task_id)
    if status:
        stmt = stmt.where(SyncRecord.status == status)
    if trigger_type:
        stmt = stmt.where(SyncRecord.trigger_type == trigger_type)
    rows = db.scalars(stmt).all()
    source_names = {s.id: s.name for s in db.scalars(select(KnowledgeSource)).all()}
    secrets = credential_service.active_secret_values()
    items = []
    for row in rows:
        payload = sync_service.serialize_sync_record(row, secrets=secrets)
        payload["source_name"] = source_names.get(row.source_id or "")
        items.append(payload)
    return _paginate(items, page, page_size)


@router.get("/sync-records/{record_id}")
def admin_get_sync_record(record_id: str, admin: CurrentAdmin, db: DbSession):
    """同步记录详情 `GET /api/admin/sync-records/{id}`（需管理员，不存在 404）。"""

    _ = admin
    record = db.get(SyncRecord, record_id)
    if record is None:
        raise AppError(404, "sync_record_not_found", "同步记录不存在")
    source = db.get(KnowledgeSource, record.source_id) if record.source_id else None
    payload = sync_service.serialize_sync_record(record)
    payload["source_name"] = source.name if source else None
    return {"item": payload}


@router.post("/sync-records/{record_id}/retry")
def admin_retry_sync_record(record_id: str, admin: CurrentAdmin, db: DbSession):
    """重试失败同步 `POST /api/admin/sync-records/{id}/retry`（需管理员，200）。

    以 `trigger_type=retry` 生成新同步记录并保留原记录；失败时同样保留旧缓存；写审计 `sync_record.retry`。
    """

    record = sync_service.retry_record(db, record_id, operator_admin_id=admin.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_SYNC_RETRY,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="sync_record",
        target_id=record_id,
        detail={"new_record_id": record.id, "status": record.status, "summary": record.summary},
    )
    db.commit()
    return {"record": sync_service.serialize_sync_record(record)}


# ======================================================================================
# 定位求助发布记录管理
# ======================================================================================


def _publish_publishers(db: Session, rows: list[PublishRecord]) -> dict[str, dict[str, Any]]:
    """为发布记录补充学生账号与站点 Hash 状态（无密码哈希/无 Hash 明文）。"""

    user_ids = [row.user_id for row in rows if row.user_id]
    if not user_ids:
        return {}
    users = {user.id: user for user in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
    profiles = {
        profile.user_id: profile
        for profile in db.scalars(select(StudentProfile).where(StudentProfile.user_id.in_(user_ids))).all()
    }
    hashes = {row.user_id: row for row in db.scalars(select(StudentVoteHash).where(StudentVoteHash.user_id.in_(user_ids))).all()}
    result: dict[str, dict[str, Any]] = {}
    for user_id in user_ids:
        user = users.get(user_id)
        if user is None:
            continue
        profile = profiles.get(user_id)
        fields = student_profile_service.profile_field_values(profile)
        hash_row = hashes.get(user_id)
        result[user_id] = {
            "user_id": user.id,
            "username": user.username,
            "student_no": fields["student_no"],
            "full_name": fields["full_name"],
            "college": fields["college"],
            "major": fields["major"],
            "vote_hash_status": "saved" if hash_row is not None else "none",
            "vote_hash_saved_at": hash_row.saved_at.isoformat() if hash_row is not None and hash_row.saved_at else None,
            "vote_hash_masked": vote_hash_service.get_masked_hash(db, user.id) if hash_row is not None else None,
        }
    return result


@router.get("/publish-records")
def admin_list_publish_records(
    admin: CurrentAdmin,
    db: DbSession,
    status: str | None = Query(default=None, max_length=24),
    mode: str | None = Query(default=None, max_length=24),
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """全部定位求助发布记录 `GET /api/admin/publish-records`（需管理员）：支持状态/模式/关键词过滤。"""

    _ = admin
    stmt = select(PublishRecord).order_by(PublishRecord.created_at.desc())
    if status:
        stmt = stmt.where(PublishRecord.status == status)
    if mode:
        stmt = stmt.where(PublishRecord.mode == mode)
    rows = list(db.scalars(stmt).all())
    q_norm = (q or "").strip().lower()
    publishers = _publish_publishers(db, rows)
    if q_norm:
        rows = [
            r
            for r in rows
            if q_norm in " ".join([r.title, r.content, r.result_message or "", r.receipt_code or "",
                                   (publishers.get(r.user_id or "") or {}).get("username") or ""]).lower()
        ]
    items = [
        help_publish_service.serialize_record(row, publisher=publishers.get(row.user_id or ""))
        for row in rows
    ]
    return _paginate(items, page, page_size)


@router.get("/publish-records/{record_id}")
def admin_get_publish_record(record_id: str, admin: CurrentAdmin, db: DbSession):
    """定位求助发布记录详情 `GET /api/admin/publish-records/{id}`（需管理员，含完整正文与脱敏备注）。"""

    _ = admin
    record = db.get(PublishRecord, record_id)
    if record is None:
        raise AppError(404, "publish_record_not_found", "发布记录不存在")
    publisher = _publish_publishers(db, [record]).get(record.user_id or "")
    return {"item": help_publish_service.serialize_record(record, include_content=True, publisher=publisher)}


@router.patch("/publish-records/{record_id}")
def admin_update_publish_record(record_id: str, payload: PublishRecordUpdateInput, admin: CurrentAdmin, db: DbSession):
    """管理员补充/修正发布记录 `PATCH /api/admin/publish-records/{id}`（需管理员）。

    可更新外部链接（仅 http/https）、回执编号、结果说明，或在人工模式下标记 `recorded_manual`；
    绝不把人工模式记录标记为 `succeeded`（不虚构自动发布成功）；写审计 `publish.admin_update`。
    """

    record = db.get(PublishRecord, record_id)
    if record is None:
        raise AppError(404, "publish_record_not_found", "发布记录不存在")
    data = payload.model_dump(exclude_unset=True)
    help_publish_service.apply_admin_update(record, data, admin.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_PUBLISH_ADMIN_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="publish_record",
        target_id=record.id,
        detail={
            "changed": list(data.keys()),
            "status": record.status,
            "content_summary": help_publish_service.content_summary(record.content),
        },
    )
    db.commit()
    db.refresh(record)
    return {"item": help_publish_service.serialize_record(record, include_content=True)}


@router.get("/vote-submissions")
def admin_list_vote_submissions(
    admin: CurrentAdmin,
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """客户端保研定位投稿记录 `GET /api/admin/vote-submissions`（需管理员）：与客户端提交同库同步。"""

    _ = admin
    return vote_submission_service.list_all_submissions(db, page=page, page_size=page_size, q=q)


@router.get("/vote-submissions/{record_id}")
def admin_get_vote_submission(record_id: str, admin: CurrentAdmin, db: DbSession):
    """客户端投稿详情 `GET /api/admin/vote-submissions/{id}`：完整投稿信息与站点反馈（投票/点赞/评论）。"""

    _ = admin
    return {"item": vote_submission_service.get_submission_detail_for_admin(db, record_id)}


@router.get("/vote-accounts")
def admin_list_vote_accounts(
    admin: CurrentAdmin,
    db: DbSession,
    q: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """站点注册/登录账号与 Hash 管理列表 `GET /api/admin/vote-accounts`（需管理员，不返回 Hash 明文）。"""

    _ = admin
    return monitor_service.list_vote_accounts(db, page=page, page_size=page_size, q=q)


# ======================================================================================
# 审计日志查询
# ======================================================================================


def _parse_bound(value: str | None, end_of_day: bool = False) -> datetime | None:
    """解析审计查询日期边界（YYYY-MM-DD 或 ISO8601），非法格式返回 None（不抛 500）。"""

    if not value:
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            base = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return base + timedelta(days=1) if end_of_day else base
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


@router.get("/audit-logs")
def admin_list_audit_logs(
    admin: CurrentAdmin,
    db: DbSession,
    action: str | None = Query(default=None, max_length=64),
    actor: str | None = Query(default=None, max_length=64),
    date_from: str | None = Query(default=None, max_length=32),
    date_to: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """审计日志查询 `GET /api/admin/audit-logs`（需管理员）：按动作、操作者、时间范围过滤，detail 已脱敏。"""

    _ = admin
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc())
    if action:
        stmt = stmt.where(AuditLog.action == action)
    rows = list(db.scalars(stmt).all())
    actor_norm = (actor or "").strip().lower()
    start = _parse_bound(date_from)
    end = _parse_bound(date_to, end_of_day=True)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        if actor_norm and actor_norm not in str(row.actor_username or "").lower():
            continue
        created = row.created_at
        if created is not None:
            aware = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            if start is not None and aware < start:
                continue
            if end is not None and aware > end:
                continue
        filtered.append(audit_service.serialize_audit(row))
    return _paginate(filtered, page, page_size)
