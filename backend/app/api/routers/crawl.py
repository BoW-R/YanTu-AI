"""一键抓取更新路由（前缀 `/api/admin/crawl`，全部要求管理员 JWT）。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Query
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin, DbSession
from app.core.errors import AppError
from app.db.models import CrawlCandidate
from app.services import crawl_service, crawl_source_service, experience_sync_service
from app.services.runtime_config_service import get_effective_settings as get_settings

router = APIRouter(prefix="/admin/crawl", tags=["admin-crawl"])


class CrawlTaskCreateInput(BaseModel):
    """一键抓取请求：目标院校、来源开关与最大候选数。"""

    target_schools: list[str] | None = None
    include_baoyanwang: bool = True
    include_suda_colleges: bool = True
    max_candidates: int | None = Field(default=None, ge=1, le=100)


class ManualCandidateCreateInput(BaseModel):
    """管理员手动新增候选链接请求。"""

    title: str = Field(min_length=1, max_length=250)
    url: str = Field(min_length=1, max_length=512)
    source_name: str = Field(min_length=1, max_length=120)
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    applicable_year: int | None = Field(default=None, ge=2000, le=2100)
    policy_type: Literal["transfer_policy", "college_policy", "other"] = "transfer_policy"
    note: str | None = Field(default=None, max_length=2000)


@router.post("/tasks", status_code=202)
def start_crawl_task(payload: CrawlTaskCreateInput, admin: CurrentAdmin, db: DbSession):
    """启动一键抓取更新（202 返回任务 ID，后台执行；并发返回 409 `crawl_in_progress`）。"""

    result = crawl_service.create_task(
        db,
        admin=admin,
        target_schools=payload.target_schools,
        include_baoyanwang=payload.include_baoyanwang,
        include_suda_colleges=payload.include_suda_colleges,
        max_candidates=payload.max_candidates,
    )
    return result


@router.get("/tasks")
def list_crawl_tasks(
    _admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """抓取任务列表分页。"""

    return crawl_service.list_tasks(db, page=page, page_size=page_size)


@router.get("/tasks/{task_id}")
def get_crawl_task(task_id: str, _admin: CurrentAdmin, db: DbSession):
    """抓取任务详情：任务、步骤与候选列表（全部脱敏）。"""

    return crawl_service.get_task_detail(db, task_id)


@router.get("/tasks/{task_id}/progress")
def get_crawl_task_progress(task_id: str, _admin: CurrentAdmin, db: DbSession):
    """抓取任务轻量进度轮询。"""

    return crawl_service.get_task_progress(db, task_id)


@router.post("/tasks/{task_id}/cancel")
def cancel_crawl_task(task_id: str, admin: CurrentAdmin, db: DbSession):
    """取消运行中的抓取任务；非运行中返回 409 `crawl_not_running`。"""

    return crawl_service.cancel_task(db, task_id=task_id, admin=admin)


@router.get("/candidates")
def list_crawl_candidates(
    _admin: CurrentAdmin,
    db: DbSession,
    status: str | None = Query(default=None, max_length=16),
    source_type: str | None = Query(default=None, max_length=24),
    task_id: str | None = Query(default=None, max_length=36),
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """候选链接列表分页（含四类核验结果与中文原因，不含原始 HTML）。"""

    return crawl_service.list_candidates(
        db, status=status, source_type=source_type, task_id=task_id, q=q, page=page, page_size=page_size
    )


def _ensure_crawl_enabled() -> None:
    settings = get_settings()
    if not getattr(settings, "crawl_enabled", True):
        raise AppError(403, "crawl_disabled", "一键抓取更新已关闭，请联系管理员检查运行配置 CRAWL_ENABLED")


@router.post("/candidates", status_code=201)
def create_manual_candidate(payload: ManualCandidateCreateInput, admin: CurrentAdmin, db: DbSession):
    """管理员手动新增候选链接：初步校验后立即执行四类核验，未通过不公开。"""

    _ensure_crawl_enabled()
    candidate = crawl_service.create_manual_candidate(
        db,
        admin=admin,
        title=payload.title,
        url=payload.url,
        source_name=payload.source_name,
        school=payload.school,
        college=payload.college,
        applicable_year=payload.applicable_year,
        policy_type=payload.policy_type,
        note=payload.note,
    )
    db.refresh(candidate)
    return {"item": crawl_service.serialize_candidate(candidate)}


@router.post("/candidates/{candidate_id}/verify")
def verify_manual_candidate(candidate_id: str, admin: CurrentAdmin, db: DbSession):
    """对未发布候选重新执行四类核验；通过后发布，未通过保持 rejected。"""

    _ensure_crawl_enabled()
    candidate = db.get(CrawlCandidate, candidate_id)
    if candidate is None:
        raise AppError(404, "candidate_not_found", "候选链接不存在")
    if candidate.status == "published":
        raise AppError(409, "candidate_published", "该候选已公开，无需重复核验")
    candidate = crawl_service.save_candidate_from_model(db, candidate, admin=admin)
    db.refresh(candidate)
    return {"item": crawl_service.serialize_candidate(candidate)}


@router.get("/sources")
def get_crawl_sources(_admin: CurrentAdmin, db: DbSession):
    """返回抓取来源配置、动态缺口提示与覆盖统计（不返回任何凭证值）。"""

    return crawl_source_service.sources_status(db=db)


@router.get("/experience-links/status")
def get_experience_links_status(_admin: CurrentAdmin, db: DbSession):
    """经验分享外链同步概览：公开数据集统计、最近任务进度、缺口摘要（规则模式，无凭证/模型密钥）。"""

    return experience_sync_service.get_experience_meta(db)


@router.post("/experience-links/sync", status_code=202)
def trigger_experience_links_sync(
    admin: CurrentAdmin,
    db: DbSession,
    background_tasks: BackgroundTasks,
):
    """一键触发保研信息网经验分享外链同步（后台线程执行；并发返回 409）。"""

    _ensure_crawl_enabled()
    result = experience_sync_service.create_run(db, admin=admin)
    background_tasks.add_task(experience_sync_service.execute_run, result["run_id"])
    return result


@router.get("/experience-links/runs/{run_id}")
def get_experience_links_run(run_id: str, _admin: CurrentAdmin, db: DbSession):
    """经验分享外链同步任务进度轮询。"""

    return experience_sync_service.get_run(db, run_id)


@router.get("/experience-links/runs")
def list_experience_links_runs(
    _admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """最近经验分享外链同步任务列表。"""

    return experience_sync_service.list_runs(db, page=page, page_size=page_size)
