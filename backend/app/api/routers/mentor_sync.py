"""导师公开信息同步管理端接口（前缀 `/api/admin/mentor-sync`，全部要求管理员 JWT）。"""
from __future__ import annotations

import csv
import io
from typing import Any, Literal

from fastapi import APIRouter, Body, File, Form, Query, UploadFile
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin, DbSession
from app.services.mentor_sync import candidate_service, job_service

router = APIRouter(prefix="/admin/mentor-sync", tags=["admin-mentor-sync"])


class JobCreateInput(BaseModel):
    """创建导师同步任务：范围（all/tier/school/college）与模式（rule/llm_summary）。"""

    scope: dict[str, Any] = Field(default_factory=lambda: {"type": "all"})
    mode: Literal["rule", "llm_summary"] = "rule"


class JobRetryInput(BaseModel):
    include_gaps: bool = False
    mode: Literal["rule", "llm_summary"] | None = None


class RerunInput(BaseModel):
    mode: Literal["rule", "llm_summary"] = "rule"


class ConfirmInput(BaseModel):
    merge_mode: Literal["strict", "fill_missing"] = "strict"


class BatchIdsInput(BaseModel):
    ids: list[str] = Field(default_factory=list, min_length=1, max_length=500)
    note: str | None = Field(default=None, max_length=500)


class BatchConfirmInput(BaseModel):
    ids: list[str] = Field(default_factory=list, min_length=1, max_length=500)
    merge_mode: Literal["strict", "fill_missing"] = "strict"


@router.get("/meta")
def get_meta(_admin: CurrentAdmin, db: DbSession):
    """队列概览、进度计数、大模型凭证状态（仅布尔）与运行能力。"""

    return job_service.get_meta(db)


@router.get("/targets")
def list_targets(
    _admin: CurrentAdmin,
    db: DbSession,
    tier: str | None = Query(default=None, max_length=64),
    school: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
):
    """目标目录与优先级队列（含各学校/学院最近状态）。"""

    return job_service.get_targets(db, tier=tier, school=school, college=college)


@router.post("/jobs", status_code=202)
def create_job(payload: JobCreateInput, admin: CurrentAdmin, db: DbSession):
    """创建同步任务（后台执行）；已有活动任务返回 409。"""

    return job_service.create_job(db, admin=admin, scope=payload.scope, mode=payload.mode)


@router.get("/jobs")
def list_jobs(
    _admin: CurrentAdmin,
    db: DbSession,
    status: str | None = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    return job_service.list_jobs(db, page=page, page_size=page_size, status=status)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, _admin: CurrentAdmin, db: DbSession):
    return job_service.get_job_detail(db, job_id)


@router.get("/jobs/{job_id}/progress")
def get_job_progress(job_id: str, _admin: CurrentAdmin, db: DbSession):
    return job_service.get_job_progress(db, job_id)


@router.post("/jobs/{job_id}/pause")
def pause_job(job_id: str, admin: CurrentAdmin, db: DbSession):
    return job_service.pause_job(db, job_id, admin)


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: str, admin: CurrentAdmin, db: DbSession):
    return job_service.resume_job(db, job_id, admin)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, admin: CurrentAdmin, db: DbSession):
    return job_service.cancel_job(db, job_id, admin)


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry_job(job_id: str, admin: CurrentAdmin, db: DbSession, payload: JobRetryInput | None = None):
    payload = payload or JobRetryInput()
    return job_service.retry_job(db, job_id, admin, include_gaps=payload.include_gaps, mode=payload.mode)


@router.post("/schools/{school}/rerun", status_code=202)
def rerun_school(school: str, admin: CurrentAdmin, db: DbSession, payload: RerunInput | None = None):
    payload = payload or RerunInput()
    return job_service.rerun_school(db, school, admin, mode=payload.mode)


@router.post("/colleges/{target_key:path}/rerun", status_code=202)
def rerun_college(target_key: str, admin: CurrentAdmin, db: DbSession, payload: RerunInput | None = None):
    payload = payload or RerunInput()
    return job_service.rerun_college(db, target_key, admin, mode=payload.mode)


@router.get("/gaps")
def list_gaps(
    _admin: CurrentAdmin,
    db: DbSession,
    job_id: str | None = Query(default=None, max_length=36),
    school: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
    outcome: str | None = Query(default=None, max_length=16),
    reason_code: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    return job_service.list_gaps(
        db,
        job_id=job_id,
        school=school,
        college=college,
        outcome=outcome,
        reason_code=reason_code,
        page=page,
        page_size=page_size,
    )


@router.get("/candidates")
def list_candidates(
    _admin: CurrentAdmin,
    db: DbSession,
    status: str | None = Query(default=None, max_length=24),
    school: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
    q: str | None = Query(default=None, max_length=200),
    job_id: str | None = Query(default=None, max_length=36),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    return candidate_service.list_candidates(
        db, status=status, school=school, college=college, q=q, job_id=job_id, page=page, page_size=page_size
    )


@router.get("/candidates/export")
def export_candidates(_admin: CurrentAdmin, db: DbSession):
    """导出候选/草稿 CSV（便于离线核对，不替代数据集导出）。"""

    data = candidate_service.list_candidates(db, page=1, page_size=5000)
    buffer = io.StringIO()
    columns = [
        "id", "status", "name", "school", "college", "title", "research_interests", "public_contact",
        "profile_source", "homepage_status", "homepage_source", "summary", "summary_source", "source_name",
        "source_url", "source_collected_at", "credibility", "confidence_note", "validation",
    ]
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for item in data["items"]:
        row = {key: item.get(key) for key in columns}
        row["research_interests"] = ";".join(item.get("research_interests") or [])
        row["validation"] = (item.get("validation") or {}).get("status") or ""
        writer.writerow(row)
    return {"filename": "mentor_sync_candidates.csv", "content": "﻿" + buffer.getvalue(), "count": len(data["items"])}


@router.get("/candidates/{candidate_id}")
def get_candidate(candidate_id: str, _admin: CurrentAdmin, db: DbSession):
    return candidate_service.get_candidate(db, candidate_id)


@router.patch("/candidates/{candidate_id}")
def edit_candidate(candidate_id: str, admin: CurrentAdmin, db: DbSession, payload: dict[str, Any] = Body(default_factory=dict)):
    return candidate_service.edit_candidate(db, candidate_id, payload, admin)


@router.post("/candidates/batch-confirm")
def batch_confirm(payload: BatchConfirmInput, admin: CurrentAdmin, db: DbSession):
    return candidate_service.batch_confirm(db, payload.ids, admin, merge_mode=payload.merge_mode)


@router.post("/candidates/batch-ignore")
def batch_ignore(payload: BatchIdsInput, admin: CurrentAdmin, db: DbSession):
    return candidate_service.ignore_candidates(db, payload.ids, admin, payload.note)


@router.post("/candidates/{candidate_id}/confirm")
def confirm_candidate(candidate_id: str, admin: CurrentAdmin, db: DbSession, payload: ConfirmInput | None = None):
    payload = payload or ConfirmInput()
    return candidate_service.confirm_candidate(db, candidate_id, admin, merge_mode=payload.merge_mode)


@router.get("/dataset/export")
def export_dataset(_admin: CurrentAdmin, db: DbSession):
    return candidate_service.export_dataset_csv(db, _admin)


@router.post("/dataset/import")
async def import_dataset(
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
    mode: str = Form(default="upsert_new"),
):
    data = await file.read()
    result = candidate_service.import_dataset_csv(
        db, filename=file.filename or "mentors.csv", data=data, mode=mode, admin=admin
    )
    return result
