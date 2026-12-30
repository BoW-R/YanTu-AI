"""导师公开信息同步任务编排：创建、后台执行、暂停/继续/取消/重试/单校重跑、进度与缺口聚合。"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import (
    MentorSyncCandidate,
    MentorSyncGap,
    MentorSyncJob,
    MentorSyncJobUnit,
    MentorSyncTargetState,
    new_id,
    utcnow,
)
from app.db.session import get_session_factory
from app.services import audit_service, credential_service
from app.services.mentor_sync import crawler, dataset_builder
from app.services.mentor_sync import fetcher as fetcher_module
from app.services.mentor_sync import llm as llm_module
from app.services.mentor_sync import targets as targets_module
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.mentor_sync.jobs")

_slot_lock = threading.Lock()
_active_job_id: str | None = None
_dataset_lock = threading.Lock()

ACTIVE_JOB_STATUSES = ("pending", "running", "paused")
TERMINAL_JOB_STATUSES = ("success", "failed", "cancelled")


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _redact(text: str | None) -> str | None:
    try:
        return credential_service.redact_sensitive(text)
    except Exception:  # noqa: BLE001
        return text


def knowledge_dir(settings: Any | None = None) -> Path:
    """解析当前知识数据目录（测试可 monkeypatch 本函数指向临时目录）。"""

    settings = settings or get_effective_settings()
    raw = Path(str(getattr(settings, "knowledge_dir", "./data/knowledge") or "./data/knowledge")).expanduser()
    if not raw.is_absolute():
        cwd_candidate = Path.cwd() / raw
        if cwd_candidate.exists():
            return cwd_candidate.resolve()
        raw = Path(__file__).resolve().parents[4] / raw
    return raw.resolve()


def _try_acquire_slot(job_id: str) -> bool:
    global _active_job_id
    with _slot_lock:
        if _active_job_id is not None and _active_job_id != job_id:
            return False
        _active_job_id = job_id
        return True


def _release_slot(job_id: str | None = None) -> None:
    global _active_job_id
    with _slot_lock:
        if job_id is None or _active_job_id == job_id:
            _active_job_id = None


def active_job_id() -> str | None:
    with _slot_lock:
        return _active_job_id


def _db_has_active_job(session: Session, *, exclude_job_id: str | None = None) -> bool:
    stmt = select(MentorSyncJob.id).where(MentorSyncJob.status.in_(ACTIVE_JOB_STATUSES))
    if exclude_job_id:
        stmt = stmt.where(MentorSyncJob.id != exclude_job_id)
    return session.scalar(stmt.limit(1)) is not None


def compute_unit_counts(session: Session, job_id: str) -> dict[str, int]:
    counts = {"total": 0, "pending": 0, "running": 0, "success": 0, "failed": 0, "gap": 0, "cancelled": 0}
    rows = session.scalars(select(MentorSyncJobUnit).where(MentorSyncJobUnit.job_id == job_id)).all()
    for unit in rows:
        key = str(unit.status or "pending")
        counts[key] = counts.get(key, 0) + 1
        counts["total"] += 1
    return counts


def compute_candidate_counts(session: Session, job_id: str) -> dict[str, int]:
    counts = {
        "total": 0, "pending_review": 0, "blocked": 0, "conflict": 0, "published": 0, "ignored": 0,
        "llm_summary": 0, "rule_summary": 0, "manual_summary": 0,
    }
    rows = session.scalars(select(MentorSyncCandidate).where(MentorSyncCandidate.job_id == job_id)).all()
    for row in rows:
        key = str(row.status or "pending_review")
        counts[key] = counts.get(key, 0) + 1
        summary_source = str(row.summary_source or "rule").lower()
        if summary_source in {"llm", "llm_summary", "llm_assisted"}:
            counts["llm_summary"] += 1
        elif summary_source in {"manual", "operator"}:
            counts["manual_summary"] += 1
        else:
            counts["rule_summary"] += 1
        counts["total"] += 1
    return counts


def _stage_detail(job: MentorSyncJob, counts: dict[str, int]) -> str:
    if job.status == "pending":
        return "等待开始抓取"
    if job.status == "paused":
        return "任务已暂停，可继续断点"
    if job.status == "cancelled":
        return "任务已取消，已生成候选与缺口保留"
    if job.status == "failed":
        return "抓取失败，请查看失败与缺口原因"
    if job.status == "success":
        return "抓取完成，候选已生成，等待人工审核确认"
    if job.current_stage == "finished":
        return "抓取完成"
    if job.current_stage:
        return f"正在处理 {job.current_stage}"
    total = int(counts.get("total") or 0)
    done = sum(int(counts.get(k) or 0) for k in ("success", "failed", "gap", "cancelled"))
    return f"正在准备抓取队列（{done}/{total} 个学院已完成）"


def fetched_mentor_count(session: Session, job_id: str | None = None) -> int:
    stmt = select(MentorSyncCandidate.school, MentorSyncCandidate.name)
    if job_id:
        stmt = stmt.where(MentorSyncCandidate.job_id == job_id)
    pairs = {(row[0], row[1]) for row in session.execute(stmt).all()}
    return len(pairs)


def serialize_unit(unit: MentorSyncJobUnit) -> dict[str, Any]:
    return {
        "id": unit.id,
        "job_id": unit.job_id,
        "target_key": unit.target_key,
        "tier": unit.tier,
        "priority": unit.priority,
        "school": unit.school,
        "college": unit.college,
        "seed_url": unit.seed_url,
        "status": unit.status,
        "stage": unit.stage,
        "attempts": unit.attempts,
        "candidate_count": unit.candidate_count,
        "profile_count": unit.profile_count,
        "gaps_count": len(unit.gaps_json or []),
        "last_error_code": unit.last_error_code,
        "last_error_message": _redact(unit.last_error_message),
        "started_at": _iso(unit.started_at),
        "finished_at": _iso(unit.finished_at),
    }


def serialize_job(job: MentorSyncJob, counts: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "id": job.id,
        "job_id": job.id,
        "status": job.status,
        "requested_mode": job.requested_mode,
        "effective_mode": job.effective_mode,
        "scope_type": job.scope_type,
        "scope": job.scope_json or {},
        "llm_degraded_reason": job.llm_degraded_reason,
        "retry_of_job_id": job.retry_of_job_id,
        "progress_percent": int(job.progress_percent or 0),
        "current_stage": job.current_stage,
        "current_stage_detail": _stage_detail(job, counts or job.counts_json or {}),
        "counts": counts or job.counts_json or {},
        "error_code": job.error_code,
        "error_message": _redact(job.error_message),
        "pause_requested": bool(job.pause_requested),
        "cancel_requested": bool(job.cancel_requested),
        "interrupt_reason": job.interrupt_reason,
        "operator_admin_id": job.operator_admin_id,
        "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at),
        "paused_at": _iso(job.paused_at),
        "finished_at": _iso(job.finished_at),
        "updated_at": _iso(job.updated_at),
    }


def _audit(
    session: Session,
    action: str,
    admin: Any,
    *,
    target_type: str = "mentor_sync_job",
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    audit_service.write_audit(
        session,
        action,
        actor_type="admin" if admin is not None else "system",
        actor_id=getattr(admin, "id", None),
        actor_username=getattr(admin, "username", None),
        target_type=target_type,
        target_id=target_id,
        detail=detail,
    )


def _scope_summary(scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "scope_type": scope.get("type") or "all",
        "tier": scope.get("tier"),
        "school": scope.get("school"),
        "college": scope.get("college") or scope.get("target_key"),
    }


def _units_for_retry(session: Session, original_job_id: str, include_gaps: bool) -> list[dict[str, Any]]:
    units = session.scalars(
        select(MentorSyncJobUnit)
        .where(MentorSyncJobUnit.job_id == original_job_id)
        .order_by(MentorSyncJobUnit.priority.asc())
    ).all()
    wanted = {"failed", "gap"} if include_gaps else {"failed"}
    result: list[dict[str, Any]] = []
    for unit in units:
        if unit.status not in wanted:
            continue
        result.append(
            {
                "target_key": unit.target_key,
                "tier": unit.tier,
                "priority": unit.priority,
                "school": unit.school,
                "college": unit.college,
                "seed_url": unit.seed_url,
                "host_allowed": True,
                "checkpoint": {},
            }
        )
    return result


def create_job(
    db: Session,
    *,
    admin: Any,
    scope: dict[str, Any] | None,
    mode: str = "rule",
    retry_of_job_id: str | None = None,
    include_gaps: bool = False,
) -> dict[str, Any]:
    """创建同步任务并在后台线程执行；并发运行返回 409。"""

    settings = get_effective_settings()
    if not bool(getattr(settings, "mentor_sync_enabled", True)):
        raise AppError(403, "mentor_sync_disabled", "导师公开信息同步已关闭，请检查运行配置 MENTOR_SYNC_ENABLED")
    if mode not in {"rule", "llm_summary"}:
        raise AppError(422, "invalid_mode", "mode 仅支持 rule 或 llm_summary")
    scope = dict(scope or {"type": "all"})
    scope_type = str(scope.get("type") or "all")
    if scope_type not in {"all", "tier", "school", "college"}:
        raise AppError(422, "invalid_scope", "scope.type 仅支持 all/tier/school/college")
    if scope_type == "tier" and not str(scope.get("tier") or "").strip():
        raise AppError(422, "invalid_scope", "按层级抓取需指定 tier")
    if scope_type == "school" and not str(scope.get("school") or "").strip():
        raise AppError(422, "invalid_scope", "按学校抓取需指定 school")
    if scope_type == "college" and not (scope.get("target_key") or (scope.get("school") and scope.get("college"))):
        raise AppError(422, "invalid_scope", "按学院抓取需指定 school + college 或 target_key")

    effective_mode = mode
    degraded_reason: str | None = None
    if mode == "llm_summary" and not bool(getattr(settings, "llm_configured", False)):
        effective_mode = "rule"
        degraded_reason = "llm_not_configured"

    allowed_hosts = targets_module.official_hosts(settings)
    catalog = targets_module.load_catalog(settings)
    if retry_of_job_id:
        original = db.get(MentorSyncJob, retry_of_job_id)
        if original is None:
            raise AppError(404, "job_not_found", "原任务不存在")
        if original.status not in TERMINAL_JOB_STATUSES:
            raise AppError(409, "invalid_state", "原任务尚未结束，不能重试")
        units = _units_for_retry(db, retry_of_job_id, include_gaps)
        if not units:
            raise AppError(422, "no_retry_units", "原任务没有可重试的失败或缺口单元")
        for unit in units:
            unit["host_allowed"] = targets_module.host_allowed(unit.get("seed_url"), allowed_hosts)
        scope = original.scope_json or scope
        scope_type = "retry"
    else:
        if scope_type == "college" and not scope.get("target_key") and scope.get("school") and scope.get("college"):
            scope["target_key"] = f"{scope['school']}|{scope['college']}"
        units = targets_module.build_units(catalog, scope=scope, allowed_hosts=allowed_hosts)
        if not units:
            raise AppError(422, "no_targets", "目标目录中没有符合范围且可抓取的学校/学院")
        for unit in units:
            unit["checkpoint"] = {}

    job_id = new_id()
    if not _try_acquire_slot(job_id):
        raise AppError(409, "mentor_sync_in_progress", "已有导师同步任务正在运行，请等待完成、暂停或取消后再试")
    try:
        if _db_has_active_job(db):
            _release_slot(job_id)
            raise AppError(409, "mentor_sync_in_progress", "已有导师同步任务正在运行，请等待完成、暂停或取消后再试")
        now = utcnow()
        job = MentorSyncJob(
            id=job_id,
            status="pending",
            requested_mode=mode,
            effective_mode=effective_mode,
            scope_type=scope_type,
            scope_json=scope,
            llm_degraded_reason=degraded_reason,
            retry_of_job_id=retry_of_job_id,
            progress_percent=0,
            counts_json={},
            operator_admin_id=getattr(admin, "id", None),
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        db.flush()
        for unit in units:
            db.add(
                MentorSyncJobUnit(
                    job_id=job_id,
                    target_key=unit["target_key"],
                    tier=unit.get("tier") or "",
                    priority=int(unit.get("priority") or 0),
                    school=unit["school"],
                    college=unit["college"],
                    seed_url=unit.get("seed_url") or "",
                    status="pending",
                    checkpoint_json=unit.get("checkpoint") or {},
                    created_at=now,
                    updated_at=now,
                )
            )
        counts = compute_unit_counts(db, job_id)
        job.counts_json = counts
        detail = {
            "job_id": job_id,
            **_scope_summary(scope),
            "requested_mode": mode,
            "effective_mode": effective_mode,
            "llm_degraded_reason": degraded_reason,
            "retry_of_job_id": retry_of_job_id,
            "unit_count": len(units),
        }
        _audit(db, audit_service.ACTION_MENTOR_SYNC_JOB_START, admin, target_id=job_id, detail=detail)
        if degraded_reason:
            _audit(
                db,
                audit_service.ACTION_MENTOR_SYNC_LLM_DEGRADED,
                admin,
                target_id=job_id,
                detail={"job_id": job_id, "reason_code": degraded_reason, "feature": "mentor_summary"},
            )
        db.commit()
    except AppError:
        raise
    except Exception:
        db.rollback()
        _release_slot(job_id)
        raise

    _start_job_thread(job_id)
    return {
        "job_id": job_id,
        "status": "pending",
        "effective_mode": effective_mode,
        "llm_degraded_reason": degraded_reason,
    }


def _start_job_thread(job_id: str) -> None:
    thread = threading.Thread(target=_run_job_thread, args=(job_id,), daemon=True, name=f"mentor-sync-{job_id[:8]}")
    try:
        thread.start()
    except Exception:  # noqa: BLE001
        _release_slot(job_id)
        session = get_session_factory()()
        try:
            job = session.get(MentorSyncJob, job_id)
            if job is not None:
                job.status = "failed"
                job.error_code = "thread_start_failed"
                job.error_message = "导师同步任务线程启动失败，请重试"
                job.finished_at = utcnow()
                job.updated_at = utcnow()
                session.commit()
        finally:
            session.close()
        raise AppError(500, "mentor_sync_start_failed", "导师同步任务启动失败，请稍后重试")


def _run_job_thread(job_id: str) -> None:
    session = get_session_factory()()
    try:
        run_job(session, job_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("导师同步任务后台执行异常（%s）", type(exc).__name__, exc_info=True)
        try:
            session.rollback()
            job = session.get(MentorSyncJob, job_id)
            if job is not None and job.status not in TERMINAL_JOB_STATUSES:
                job.status = "failed"
                job.error_code = "job_execution_failed"
                job.error_message = "同步任务执行异常，已保留已生成候选与缺口"
                job.finished_at = utcnow()
                job.updated_at = utcnow()
                session.commit()
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        _release_slot(job_id)


def _should_stop(session: Session, job_id: str) -> bool:
    session.expire_all()
    job = session.get(MentorSyncJob, job_id)
    if job is None:
        return True
    return bool(job.pause_requested or job.cancel_requested or job.status in {"paused", "cancelled"})


def _save_checkpoint(session: Session, unit_id: str, checkpoint: dict[str, Any]) -> None:
    session.expire_all()
    unit = session.get(MentorSyncJobUnit, unit_id)
    if unit is None:
        return
    unit.checkpoint_json = checkpoint
    unit.updated_at = utcnow()
    try:
        session.commit()
    except Exception:  # noqa: BLE001
        session.rollback()


def _upsert_candidate(session: Session, job: MentorSyncJob, unit: MentorSyncJobUnit, data: dict[str, Any]) -> MentorSyncCandidate:
    fingerprint = str(data.get("fingerprint") or crawler.mentor_fingerprint(
        data.get("school") or "", data.get("name") or "", data.get("profile_source"), data.get("source_url")
    ))
    existing = session.scalar(
        select(MentorSyncCandidate)
        .where(MentorSyncCandidate.fingerprint == fingerprint, MentorSyncCandidate.job_id == job.id)
        .order_by(MentorSyncCandidate.created_at.asc())
    )
    # 同一任务内同一学校+姓名已存在人工编辑过的候选时保留人工内容
    same_person = session.scalar(
        select(MentorSyncCandidate)
        .where(
            MentorSyncCandidate.school == (data.get("school") or ""),
            MentorSyncCandidate.name == (data.get("name") or ""),
            MentorSyncCandidate.job_id == job.id,
        )
        .order_by(MentorSyncCandidate.created_at.asc())
    )
    target = existing or same_person
    validation = data.get("validation") if isinstance(data.get("validation"), dict) else {"status": data.get("status") or "pending_review", "errors": [], "warnings": []}
    status = str(validation.get("status") or data.get("status") or "pending_review")
    if target is not None and target.manual_edited:
        # 人工已编辑：只更新校验结果与任务关联，不覆盖人工字段
        target.validation_json = validation
        if target.status in {"pending_review", "blocked"}:
            target.status = status
        target.updated_at = utcnow()
        return target
    if target is None:
        target = MentorSyncCandidate(id=new_id(), fingerprint=fingerprint, created_at=utcnow())
        session.add(target)
    target.job_id = job.id
    target.unit_id = unit.id
    target.school = str(data.get("school") or "")
    target.college = data.get("college")
    target.department = data.get("department")
    target.name = str(data.get("name") or "")
    target.title = data.get("title")
    target.research_interests_json = list(data.get("research_interests") or [])
    target.public_contact = data.get("public_contact")
    target.profile_source = data.get("profile_source")
    target.homepage_status = str(data.get("homepage_status") or "missing")
    target.homepage_source = data.get("homepage_source")
    target.homepage_note = data.get("homepage_note")
    target.source_name = str(data.get("source_name") or "")
    target.source_url = data.get("source_url")
    target.source_collected_at = data.get("source_collected_at")
    target.applicable_year = data.get("applicable_year")
    target.credibility = str(data.get("credibility") or "pending_verification")
    target.confidence_note = data.get("confidence_note")
    target.summary = data.get("summary")
    target.summary_source = str(data.get("summary_source") or "rule")
    target.llm_model = data.get("llm_model")
    target.evidence_url = data.get("evidence_url")
    target.evidence_excerpt = data.get("evidence_excerpt")
    target.field_evidence_json = data.get("field_evidence") or {}
    target.raw_facts_json = data.get("raw_facts") or {}
    target.validation_json = validation
    if target.status in {"published", "ignored", "conflict"}:
        pass
    else:
        target.status = status
    target.updated_at = utcnow()
    return target


def _store_gaps(session: Session, job: MentorSyncJob, unit: MentorSyncJobUnit, gaps: list[dict[str, Any]]) -> None:
    for gap in gaps or []:
        session.add(
            MentorSyncGap(
                job_id=job.id,
                unit_id=unit.id,
                tier=unit.tier,
                school=unit.school,
                college=unit.college,
                stage=str(gap.get("stage") or ""),
                target_url=str(gap.get("target_url") or "")[:500],
                outcome=str(gap.get("outcome") or "missing"),
                reason_code=str(gap.get("reason_code") or "unknown"),
                reason_message=str(gap.get("reason_message") or ""),
                retryable=bool(gap.get("retryable")),
                attempts=int(gap.get("attempts") or 0),
                occurred_at=utcnow(),
            )
        )


def _update_target_state(session: Session, job: MentorSyncJob, unit: MentorSyncJobUnit) -> None:
    state = session.get(MentorSyncTargetState, unit.target_key)
    now = utcnow()
    if state is None:
        state = MentorSyncTargetState(target_key=unit.target_key, tier=unit.tier, school=unit.school, college=unit.college)
        session.add(state)
    state.tier = unit.tier or state.tier
    state.school = unit.school
    state.college = unit.college
    state.last_status = unit.status
    state.last_job_id = job.id
    state.last_attempt_at = now
    if unit.status == "success":
        state.last_success_at = now
    state.gap_count = len(unit.gaps_json or [])
    state.candidate_count = int(unit.candidate_count or 0)
    state.fetched_mentor_count = int(unit.profile_count or 0)
    state.updated_at = now


def run_job(session: Session, job_id: str, *, crawler_func: Any | None = None, fetcher: Any | None = None) -> None:
    """执行任务（后台线程与测试直接调用）；暂停/取消时保存单元断点并保留候选与缺口。"""

    session.expire_all()
    job = session.get(MentorSyncJob, job_id)
    if job is None:
        _release_slot(job_id)
        return
    if job.status in TERMINAL_JOB_STATUSES:
        _release_slot(job_id)
        return
    settings = get_effective_settings()
    allowed_hosts = targets_module.official_hosts(settings)
    crawl_func = crawler_func or crawler.crawl_unit
    now = utcnow()
    job.status = "running"
    job.started_at = job.started_at or now
    job.updated_at = now
    session.commit()

    try:
        units = session.scalars(
            select(MentorSyncJobUnit)
            .where(MentorSyncJobUnit.job_id == job_id)
            .order_by(MentorSyncJobUnit.priority.asc(), MentorSyncJobUnit.created_at.asc())
        ).all()
        for unit in units:
            session.expire_all()
            current_job = session.get(MentorSyncJob, job_id)
            if current_job is None:
                return
            if current_job.cancel_requested:
                _mark_job_cancelled(session, current_job)
                return
            if current_job.pause_requested:
                _mark_job_paused(session, current_job)
                return
            unit = session.get(MentorSyncJobUnit, unit.id)
            if unit is None or unit.status in {"success", "failed", "gap", "cancelled"}:
                continue
            if unit.status == "pending" or unit.status == "running":
                unit.status = "running"
                unit.stage = "start"
                unit.attempts = int(unit.attempts or 0) + 1
                unit.started_at = unit.started_at or utcnow()
                unit.updated_at = utcnow()
                job = session.get(MentorSyncJob, job_id)
                job.current_stage = f"{unit.target_key}"
                job.updated_at = utcnow()
                session.commit()

            unit_dict = {
                "target_key": unit.target_key,
                "tier": unit.tier,
                "priority": unit.priority,
                "school": unit.school,
                "college": unit.college,
                "seed_url": unit.seed_url,
                "host_allowed": targets_module.host_allowed(unit.seed_url, allowed_hosts),
                "checkpoint": dict(unit.checkpoint_json or {}),
            }
            result = crawl_func(
                unit_dict,
                settings=settings,
                allowed_hosts=allowed_hosts,
                mode=job.effective_mode,
                fetcher=fetcher,
                should_stop=lambda: _should_stop(session, job_id),
                on_checkpoint=lambda cp, uid=unit.id: _save_checkpoint(session, uid, cp),
            )
            job = session.get(MentorSyncJob, job_id)
            unit = session.get(MentorSyncJobUnit, unit.id)
            if job is None or unit is None:
                return
            for cand in result.get("candidates") or []:
                _upsert_candidate(session, job, unit, cand)
            _store_gaps(session, job, unit, result.get("gaps") or [])
            unit.checkpoint_json = result.get("checkpoint") or unit.checkpoint_json or {}
            unit.gaps_json = list(result.get("gaps") or [])
            unit.candidate_count = len({(c.get("school"), c.get("name")) for c in result.get("candidates") or []})
            unit.profile_count = int(result.get("profile_count") or 0)
            unit.stage = result.get("stage")
            unit.updated_at = utcnow()
            result_status = str(result.get("status") or "failed")
            if result_status == "pending":
                unit.status = "pending"
            else:
                unit.status = result_status
                unit.finished_at = utcnow()
                first_gap = (result.get("gaps") or [None])[0]
                if result_status in {"failed", "gap"} and isinstance(first_gap, dict):
                    unit.last_error_code = first_gap.get("reason_code")
                    unit.last_error_message = first_gap.get("reason_message")
            _update_target_state(session, job, unit)
            if result.get("llm_degraded_reason") and not job.llm_degraded_reason:
                job.llm_degraded_reason = str(result.get("llm_degraded_reason"))
            counts = compute_unit_counts(session, job_id)
            done = counts["success"] + counts["failed"] + counts["gap"] + counts["cancelled"]
            total = max(1, counts["total"])
            job.counts_json = counts
            job.progress_percent = min(99, int(done * 100 / total))
            job.updated_at = utcnow()
            session.commit()
            if result_status == "pending":
                session.expire_all()
                current_job = session.get(MentorSyncJob, job_id)
                if current_job is not None and current_job.cancel_requested:
                    _mark_job_cancelled(session, current_job)
                elif current_job is not None:
                    _mark_job_paused(session, current_job)
                return

        session.expire_all()
        job = session.get(MentorSyncJob, job_id)
        if job is None:
            return
        if job.cancel_requested:
            _mark_job_cancelled(session, job)
            return
        if job.pause_requested:
            _mark_job_paused(session, job)
            return
        counts = compute_unit_counts(session, job_id)
        job.counts_json = counts
        job.progress_percent = 100
        job.finished_at = utcnow()
        job.updated_at = utcnow()
        job.current_stage = "finished"
        if counts.get("failed", 0) and not counts.get("success", 0) and not counts.get("gap", 0):
            job.status = "failed"
            job.error_code = "units_failed"
            job.error_message = "全部抓取单元失败，已保留失败原因与缺口清单，未写入导师数据集"
        else:
            job.status = "success"
        duration_ms = None
        if job.started_at and job.finished_at:
            start = job.started_at if job.started_at.tzinfo else job.started_at.replace(tzinfo=timezone.utc)
            end = job.finished_at if job.finished_at.tzinfo else job.finished_at.replace(tzinfo=timezone.utc)
            duration_ms = int((end - start).total_seconds() * 1000)
        _audit(
            session,
            audit_service.ACTION_MENTOR_SYNC_JOB_FINISH,
            None,
            target_id=job_id,
            detail={
                "job_id": job_id,
                "status": job.status,
                "counts": counts,
                "duration_ms": duration_ms,
                "error_code": job.error_code,
            },
        )
        session.commit()
    finally:
        _release_slot(job_id)


def _mark_job_paused(session: Session, job: MentorSyncJob) -> None:
    job.status = "paused"
    job.pause_requested = False
    job.paused_at = utcnow()
    job.updated_at = utcnow()
    job.counts_json = compute_unit_counts(session, job.id)
    session.commit()


def _mark_job_cancelled(session: Session, job: MentorSyncJob, admin: Any = None) -> None:
    now = utcnow()
    job.status = "cancelled"
    job.cancel_requested = True
    job.finished_at = now
    job.updated_at = now
    job.counts_json = compute_unit_counts(session, job.id)
    for unit in session.scalars(select(MentorSyncJobUnit).where(MentorSyncJobUnit.job_id == job.id)).all():
        if unit.status in {"pending", "running"}:
            unit.status = "cancelled"
            unit.finished_at = now
            unit.updated_at = now
    _audit(
        session,
        audit_service.ACTION_MENTOR_SYNC_JOB_CANCEL,
        admin,
        target_id=job.id,
        detail={"job_id": job.id, "status": job.status, "counts": job.counts_json},
    )
    session.commit()


def pause_job(db: Session, job_id: str, admin: Any) -> dict[str, Any]:
    job = db.get(MentorSyncJob, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    if job.status != "running":
        raise AppError(409, "invalid_state", "仅运行中的任务可以暂停")
    job.pause_requested = True
    job.updated_at = utcnow()
    _audit(db, audit_service.ACTION_MENTOR_SYNC_JOB_PAUSE, admin, target_id=job_id, detail={"job_id": job_id, "status": job.status})
    db.commit()
    return serialize_job(job, compute_unit_counts(db, job_id))


def resume_job(db: Session, job_id: str, admin: Any) -> dict[str, Any]:
    job = db.get(MentorSyncJob, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    if job.status != "paused":
        raise AppError(409, "invalid_state", "仅已暂停的任务可以继续")
    if _db_has_active_job(db, exclude_job_id=job_id) or not _try_acquire_slot(job_id):
        raise AppError(409, "mentor_sync_in_progress", "已有其他导师同步任务正在运行")
    try:
        job.status = "pending"
        job.pause_requested = False
        job.paused_at = None
        job.updated_at = utcnow()
        _audit(db, audit_service.ACTION_MENTOR_SYNC_JOB_RESUME, admin, target_id=job_id, detail={"job_id": job_id, "status": "pending"})
        db.commit()
    except Exception:
        db.rollback()
        _release_slot(job_id)
        raise
    _start_job_thread(job_id)
    return serialize_job(job, compute_unit_counts(db, job_id))


def cancel_job(db: Session, job_id: str, admin: Any) -> dict[str, Any]:
    job = db.get(MentorSyncJob, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    if job.status not in {"pending", "running", "paused"}:
        raise AppError(409, "invalid_state", "仅待抓取/进行中/已暂停任务可以取消")
    job.cancel_requested = True
    _mark_job_cancelled(db, job, admin=admin)
    db.commit()
    return serialize_job(job, compute_unit_counts(db, job_id))


def retry_job(db: Session, job_id: str, admin: Any, *, include_gaps: bool = False, mode: str | None = None) -> dict[str, Any]:
    original = db.get(MentorSyncJob, job_id)
    if original is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    result = create_job(
        db,
        admin=admin,
        scope=original.scope_json or {"type": "all"},
        mode=mode or original.requested_mode or "rule",
        retry_of_job_id=job_id,
        include_gaps=include_gaps,
    )
    _audit(
        db,
        audit_service.ACTION_MENTOR_SYNC_JOB_RETRY,
        admin,
        target_id=result["job_id"],
        detail={"job_id": result["job_id"], "retry_of_job_id": job_id, "include_gaps": include_gaps},
    )
    db.commit()
    return result


def rerun_school(db: Session, school: str, admin: Any, *, mode: str = "rule") -> dict[str, Any]:
    return create_job(db, admin=admin, scope={"type": "school", "school": school}, mode=mode)


def rerun_college(db: Session, target_key: str, admin: Any, *, mode: str = "rule") -> dict[str, Any]:
    return create_job(db, admin=admin, scope={"type": "college", "target_key": target_key}, mode=mode)


def list_jobs(db: Session, *, page: int = 1, page_size: int = 20, status: str | None = None) -> dict[str, Any]:
    stmt = select(MentorSyncJob).order_by(MentorSyncJob.created_at.desc())
    if status:
        stmt = stmt.where(MentorSyncJob.status == status)
    rows = list(db.scalars(stmt).all())
    total = len(rows)
    start = (page - 1) * page_size
    items = [serialize_job(row, compute_unit_counts(db, row.id)) for row in rows[start : start + page_size]]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_job_detail(db: Session, job_id: str) -> dict[str, Any]:
    job = db.get(MentorSyncJob, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    units = db.scalars(
        select(MentorSyncJobUnit).where(MentorSyncJobUnit.job_id == job_id).order_by(MentorSyncJobUnit.priority.asc())
    ).all()
    gaps = db.scalars(
        select(MentorSyncGap).where(MentorSyncGap.job_id == job_id).order_by(MentorSyncGap.created_at.desc()).limit(200)
    ).all()
    candidates = db.scalars(
        select(MentorSyncCandidate).where(MentorSyncCandidate.job_id == job_id).order_by(MentorSyncCandidate.created_at.desc()).limit(200)
    ).all()
    return {
        "job": serialize_job(job, compute_unit_counts(db, job_id)),
        "units": [serialize_unit(unit) for unit in units],
        "gaps": [serialize_gap(gap) for gap in gaps],
        "candidates": [serialize_candidate_ref(cand) for cand in candidates],
        "candidate_counts": compute_candidate_counts(db, job_id),
        "fetched_mentor_count": fetched_mentor_count(db, job_id),
    }


def get_job_progress(db: Session, job_id: str) -> dict[str, Any]:
    job = db.get(MentorSyncJob, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "导师同步任务不存在")
    units = db.scalars(
        select(MentorSyncJobUnit).where(MentorSyncJobUnit.job_id == job_id).order_by(MentorSyncJobUnit.priority.asc())
    ).all()
    counts = compute_unit_counts(db, job_id)
    candidate_counts = compute_candidate_counts(db, job_id)
    gaps_count = len(db.scalars(select(MentorSyncGap).where(MentorSyncGap.job_id == job_id)).all())
    settings = get_effective_settings()
    llm_info = llm_module.initiator_supports_llm(settings)
    requested_ai = job.requested_mode == "llm_summary" or job.effective_mode == "llm_summary"
    ai_enabled = job.effective_mode == "llm_summary"
    if ai_enabled:
        ai_note = (
            f"AI 辅助摘要已启用（{llm_info.get('llm_provider') or 'openai_compatible'} / "
            f"{llm_info.get('llm_model') or '已配置模型'}）：仅对长文或规则摘要不足的主页调用模型，"
            "输出须通过姓名、官方域名、100~200 字长度与原文逐字引文校验，结果只进入待审核候选。"
        )
    elif job.llm_degraded_reason:
        ai_note = (
            "AI 介入未发生：运行配置未提供完整大模型凭证，任务已自动降级为规则模式；"
            "列表解析、字段提取与摘要均由规则完成。"
        )
    else:
        ai_note = "当前为规则模式，无需 AI 介入；列表解析、字段提取与摘要均由规则完成。"
    return {
        "job_id": job_id,
        "status": job.status,
        "effective_mode": job.effective_mode,
        "requested_mode": job.requested_mode,
        "llm_degraded_reason": job.llm_degraded_reason,
        "progress_percent": int(job.progress_percent or 0),
        "current_stage": job.current_stage,
        "current_stage_detail": _stage_detail(job, counts),
        "counts": counts,
        "schools": sorted({unit.school for unit in units}),
        "colleges": [serialize_unit(unit) for unit in units],
        "fetched_mentor_count": fetched_mentor_count(db, job_id),
        "candidates": candidate_counts,
        "gaps_count": gaps_count,
        "ai_intervention": {
            "requested": requested_ai,
            "enabled": ai_enabled,
            "degraded_reason": job.llm_degraded_reason,
            "provider": llm_info.get("llm_provider") if ai_enabled else None,
            "model": llm_info.get("llm_model") if ai_enabled else None,
            "summary_count": int(candidate_counts.get("llm_summary") or 0),
            "rule_summary_count": int(candidate_counts.get("rule_summary") or 0),
            "manual_summary_count": int(candidate_counts.get("manual_summary") or 0),
            "note": ai_note,
        },
        "error_code": job.error_code,
        "error_message": _redact(job.error_message),
        "updated_at": _iso(job.updated_at),
    }


def serialize_gap(gap: MentorSyncGap) -> dict[str, Any]:
    return {
        "id": gap.id,
        "job_id": gap.job_id,
        "unit_id": gap.unit_id,
        "tier": gap.tier,
        "school": gap.school,
        "college": gap.college,
        "stage": gap.stage,
        "target_url": gap.target_url,
        "outcome": gap.outcome,
        "reason_code": gap.reason_code,
        "reason_message": gap.reason_message,
        "retryable": bool(gap.retryable),
        "attempts": gap.attempts,
        "occurred_at": _iso(gap.occurred_at),
    }


def serialize_candidate_ref(candidate: MentorSyncCandidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "job_id": candidate.job_id,
        "name": candidate.name,
        "school": candidate.school,
        "college": candidate.college,
        "profile_source": candidate.profile_source,
        "summary": candidate.summary,
        "source_name": candidate.source_name,
        "status": candidate.status,
        "homepage_status": candidate.homepage_status,
        "summary_source": candidate.summary_source,
    }


def list_gaps(
    db: Session,
    *,
    job_id: str | None = None,
    school: str | None = None,
    college: str | None = None,
    outcome: str | None = None,
    reason_code: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    stmt = select(MentorSyncGap).order_by(MentorSyncGap.created_at.desc())
    if job_id:
        stmt = stmt.where(MentorSyncGap.job_id == job_id)
    if school:
        stmt = stmt.where(MentorSyncGap.school == school)
    if college:
        stmt = stmt.where(MentorSyncGap.college == college)
    if outcome:
        stmt = stmt.where(MentorSyncGap.outcome == outcome)
    if reason_code:
        stmt = stmt.where(MentorSyncGap.reason_code == reason_code)
    rows = list(db.scalars(stmt).all())
    reason_counts: dict[str, int] = {}
    for row in rows:
        reason_counts[row.reason_code] = reason_counts.get(row.reason_code, 0) + 1
    total = len(rows)
    start = (page - 1) * page_size
    return {
        "items": [serialize_gap(row) for row in rows[start : start + page_size]],
        "total": total,
        "page": page,
        "page_size": page_size,
        "reason_counts": reason_counts,
    }


def _target_states(db: Session) -> dict[str, MentorSyncTargetState]:
    return {row.target_key: row for row in db.scalars(select(MentorSyncTargetState)).all()}


def get_targets(
    db: Session,
    *,
    tier: str | None = None,
    school: str | None = None,
    college: str | None = None,
) -> dict[str, Any]:
    settings = get_effective_settings()
    catalog = targets_module.load_catalog(settings)
    allowed_hosts = targets_module.official_hosts(settings)
    states = _target_states(db)
    units = targets_module.build_units(catalog, scope={"type": "all"}, allowed_hosts=allowed_hosts)
    items: list[dict[str, Any]] = []
    for unit in units:
        if tier and tier not in (catalog_tiers(catalog, unit["school"])):
            continue
        if school and unit["school"] != school:
            continue
        if college and unit["college"] != college and unit["target_key"] != college:
            continue
        state = states.get(unit["target_key"])
        items.append(
            {
                **unit,
                "last_status": state.last_status if state else "pending",
                "last_job_id": state.last_job_id if state else None,
                "last_attempt_at": _iso(state.last_attempt_at) if state else None,
                "last_success_at": _iso(state.last_success_at) if state else None,
                "gap_count": state.gap_count if state else 0,
                "candidate_count": state.candidate_count if state else 0,
                "fetched_mentor_count": state.fetched_mentor_count if state else 0,
            }
        )
    return {
        "items": items,
        "total": len(items),
        "tiers": catalog.tiers,
        "schools": sorted({unit["school"] for unit in units}),
        "included_scope_note": catalog.included_scope_note,
    }


def catalog_tiers(catalog: targets_module.TargetCatalog, school: str) -> list[str]:
    for item in catalog.schools:
        if item.school == school:
            return list(item.tiers)
    return []


def get_meta(db: Session) -> dict[str, Any]:
    settings = get_effective_settings()
    catalog = targets_module.load_catalog(settings)
    allowed_hosts = targets_module.official_hosts(settings)
    units = targets_module.build_units(catalog, scope={"type": "all"}, allowed_hosts=allowed_hosts)
    states = _target_states(db)
    status_counts = {"pending": 0, "running": 0, "success": 0, "failed": 0, "gap": 0, "cancelled": 0}
    fetched_from_states = 0
    for unit in units:
        state = states.get(unit["target_key"])
        status = state.last_status if state else "pending"
        if status == "cancelled":
            status = "pending"
        status_counts[status] = status_counts.get(status, 0) + 1
        fetched_from_states += int(state.fetched_mentor_count or 0) if state else 0
    latest = db.scalar(select(MentorSyncJob).order_by(MentorSyncJob.created_at.desc()).limit(1))
    knowledge_dir_path = knowledge_dir(settings)
    approved_count = len(dataset_builder.load_approved_records(knowledge_dir_path))
    total_candidates = len(db.scalars(select(MentorSyncCandidate.id)).all())
    published_candidates = len(db.scalars(select(MentorSyncCandidate.id).where(MentorSyncCandidate.status == "published")).all())
    llm_info = llm_module.initiator_supports_llm(settings)
    return {
        "targets": {
            "school_count": len({unit["school"] for unit in units}),
            "college_count": len(units),
            "tiers": catalog.tiers,
            "included_scope_note": catalog.included_scope_note,
            "updated_at": catalog.updated_at,
        },
        "counts": status_counts,
        "total_targets": len(units),
        "fetched_mentor_count": fetched_mentor_count(db),
        "published_mentor_count": approved_count,
        "candidate_count": total_candidates,
        "published_candidate_count": published_candidates,
        "llm_configured": bool(llm_info.get("llm_configured")),
        "llm_provider": llm_info.get("llm_provider"),
        "llm_model": llm_info.get("llm_model"),
        "playwright_available": bool(fetcher_module.playwright_available()),
        "runtime": {
            "min_interval_seconds": float(getattr(settings, "mentor_sync_min_interval_seconds", 1.0) or 1.0),
            "robots_respected": True,
            "max_pages_per_unit": int(getattr(settings, "mentor_sync_max_pages_per_unit", 20) or 20),
            "max_profiles_per_unit": int(getattr(settings, "mentor_sync_max_profiles_per_unit", 120) or 120),
            "cache_enabled": bool(getattr(settings, "mentor_sync_cache_enabled", True)),
            "playwright_enabled": bool(getattr(settings, "mentor_sync_enable_playwright", True)),
        },
        "last_job": serialize_job(latest, compute_unit_counts(db, latest.id)) if latest else None,
    }


def recover_interrupted_jobs() -> int:
    """服务启动时将运行中的任务恢复为暂停状态，保留断点允许继续。"""

    session = get_session_factory()()
    try:
        jobs = session.scalars(select(MentorSyncJob).where(MentorSyncJob.status.in_(("pending", "running")))).all()
        count = 0
        for job in jobs:
            job.status = "paused"
            job.pause_requested = False
            job.paused_at = utcnow()
            job.interrupt_reason = "server_restart"
            job.updated_at = utcnow()
            count += 1
        if count:
            session.commit()
        return count
    finally:
        session.close()
