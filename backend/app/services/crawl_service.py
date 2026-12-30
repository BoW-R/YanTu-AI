"""一键抓取更新编排服务：任务生命周期、阶段步骤、进度、取消、单飞锁、发布事务与回滚。

核心约束：
- 抓取/核验过程只写新增表 `crawl_tasks/crawl_steps/crawl_candidates`；
- 仅在最终发布事务中写入 `curated_links` 与 `knowledge_entries`，任一异常整事务回滚，旧公开数据不变；
- 失败或取消保留旧数据，候选未核验/未通过不公开，不编造链接；
- 同一时刻只允许一个抓取任务运行（进程内单飞锁 + 数据库活跃任务检查）；
- 错误消息与审计均脱敏，不包含任何凭证、Cookie 或 Token。
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import (
    CrawlCandidate,
    CrawlStep,
    CrawlTask,
    CuratedLink,
    KnowledgeEntry,
    new_id,
    utcnow,
)
from app.db.session import get_session_factory
from app.services import (
    audit_service,
    crawl_source_service,
    crawl_verification_service,
    credential_service,
)
from app.services.baoyanwang_service import BaoyanwangError
from app.services.crawl_verification_service import normalize_url_key
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.crawl")

PHASE_STEPS: list[tuple[str, str, str, str]] = [
    ("prepare", "prepare/config", "准备抓取参数与来源清单", "准备"),
    ("source_baoyanwang", "baoyanwang/fetch", "保研信息网目标院校推免信息", "保研信息网"),
    ("source_suda", "suda/colleges", "苏大各学院官网政策发现", "苏大各学院"),
    ("extract", "extract/llm", "大模型识别归纳", "识别归纳"),
    ("verify", "verify/candidates", "四类核验（逐条）", "核验"),
    ("publish", "publish/curated", "发布到公开库", "发布"),
]
STEP_BY_KEY = {item[1]: item for item in PHASE_STEPS}

_slot_lock = threading.Lock()
_active_task_id: str | None = None


def _try_acquire_slot(task_id: str) -> bool:
    global _active_task_id
    with _slot_lock:
        if _active_task_id is not None:
            return False
        _active_task_id = task_id
        return True


def _release_slot(task_id: str | None = None) -> None:
    global _active_task_id
    with _slot_lock:
        if task_id is None or _active_task_id == task_id:
            _active_task_id = None


def active_task_id() -> str | None:
    with _slot_lock:
        return _active_task_id


def _redact(text: str | None) -> str | None:
    try:
        return credential_service.redact_sensitive(text, credential_service.active_secret_values())
    except Exception:  # noqa: BLE001
        return credential_service.redact_sensitive(text)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _empty_counts() -> dict[str, int]:
    return {
        "total": 0,
        "pending": 0,
        "verifying": 0,
        "verified": 0,
        "rejected": 0,
        "published": 0,
        "discarded": 0,
    }


def compute_counts(session: Session, task_id: str | None) -> dict[str, int]:
    counts = _empty_counts()
    if not task_id:
        return counts
    rows = session.execute(
        select(CrawlCandidate.status, func.count())
        .where(CrawlCandidate.task_id == task_id)
        .group_by(CrawlCandidate.status)
    ).all()
    for status, count in rows:
        key = str(status or "pending")
        if key in counts:
            counts[key] = int(count or 0)
        counts["total"] += int(count or 0)
    return counts


def serialize_task(task: CrawlTask, counts: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "id": task.id,
        "status": task.status,
        "trigger_type": task.trigger_type,
        "operator_admin_id": task.operator_admin_id,
        "target_schools": task.target_schools or [],
        "source_flags": task.source_flags or {},
        "started_at": _iso(task.started_at),
        "finished_at": _iso(task.finished_at),
        "progress_percent": int(task.progress_percent or 0),
        "current_phase": task.current_phase,
        "summary": _redact(task.summary) or "",
        "error_code": task.error_code,
        "error_message": _redact(task.error_message),
        "cancel_requested": bool(task.cancel_requested),
        "counts": counts or (task.counts_json or _empty_counts()),
        "created_at": _iso(task.created_at),
        "updated_at": _iso(task.updated_at),
    }


def serialize_step(step: CrawlStep) -> dict[str, Any]:
    return {
        "id": step.id,
        "task_id": step.task_id,
        "sequence": int(step.sequence or 0),
        "phase": step.phase,
        "step_key": step.step_key,
        "label": step.label,
        "status": step.status,
        "detail": _redact(step.detail),
        "started_at": _iso(step.started_at),
        "finished_at": _iso(step.finished_at),
    }


def serialize_candidate(candidate: CrawlCandidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "task_id": candidate.task_id,
        "source_type": candidate.source_type,
        "source_name": candidate.source_name,
        "source_url": credential_service.safe_public_url(candidate.source_url),
        "candidate_url": credential_service.safe_public_url(candidate.candidate_url),
        "title": candidate.title,
        "school": candidate.school,
        "college": candidate.college,
        "applicable_year": candidate.applicable_year,
        "policy_type": candidate.policy_type,
        "published_date": candidate.published_date,
        "summary": _redact(candidate.summary),
        "content_excerpt": _redact(candidate.content_excerpt),
        "extracted_by": candidate.extracted_by,
        "llm_model": candidate.llm_model,
        "status": candidate.status,
        "verification": candidate.verification_json or {},
        "failure_reason": _redact(candidate.failure_reason),
        "curated_link_id": candidate.curated_link_id,
        "entry_id": candidate.entry_id,
        "created_by_admin_id": candidate.created_by_admin_id,
        "is_public": candidate.status == "published",
        "created_at": _iso(candidate.created_at),
        "updated_at": _iso(candidate.updated_at),
    }


def _db_has_active_task(session: Session, exclude_task_id: str | None = None) -> bool:
    stmt = select(CrawlTask.id).where(CrawlTask.status.in_(("pending", "running")))
    if exclude_task_id:
        stmt = stmt.where(CrawlTask.id != exclude_task_id)
    return session.scalar(stmt.limit(1)) is not None


def create_task(
    db: Session,
    *,
    admin: Any,
    target_schools: list[str] | None,
    include_baoyanwang: bool = True,
    include_suda_colleges: bool = True,
    max_candidates: int | None = None,
) -> dict[str, Any]:
    """创建一键抓取任务并启动后台线程（单飞；并发/已有运行任务返回 409）。"""

    settings = get_effective_settings()
    if not getattr(settings, "crawl_enabled", True):
        raise AppError(403, "crawl_disabled", "一键抓取更新已关闭，请联系管理员检查运行配置 CRAWL_ENABLED")
    targets: list[str] = []
    for raw in target_schools or []:
        name = str(raw).strip()[:64]
        if name and name not in targets:
            targets.append(name)
    if not targets:
        for raw in str(getattr(settings, "crawl_target_schools", "") or "").split(","):
            name = raw.strip()[:64]
            if name and name not in targets:
                targets.append(name)
    if not targets:
        raise AppError(422, "target_schools_required", "请填写要抓取的目标院校名称（至少一个），避免漫无目的全站抓取")
    if not include_baoyanwang and not include_suda_colleges:
        raise AppError(422, "validation_error", "至少需要选择一个抓取来源")
    limit = int(max_candidates if max_candidates is not None else getattr(settings, "crawl_max_candidates", 30) or 30)
    if limit < 1 or limit > 100:
        raise AppError(422, "validation_error", "最大候选数需为 1-100 的整数")

    task_id = new_id()
    if not _try_acquire_slot(task_id):
        raise AppError(409, "crawl_in_progress", "已有抓取任务正在运行，请等待完成或取消后再试")
    try:
        if _db_has_active_task(db):
            _release_slot(task_id)
            raise AppError(409, "crawl_in_progress", "已有抓取任务正在运行，请等待完成或取消后再试")
        now = utcnow()
        task = CrawlTask(
            id=task_id,
            status="pending",
            trigger_type="manual",
            operator_admin_id=getattr(admin, "id", None),
            target_schools=targets,
            source_flags={
                "baoyanwang": bool(include_baoyanwang),
                "suda_colleges": bool(include_suda_colleges),
                "max_candidates": limit,
            },
            progress_percent=0,
            counts_json=_empty_counts(),
            created_at=now,
            updated_at=now,
        )
        db.add(task)
        db.flush()
        for index, (phase, step_key, label, _short) in enumerate(PHASE_STEPS, start=1):
            db.add(
                CrawlStep(
                    task_id=task_id,
                    sequence=index,
                    phase=phase,
                    step_key=step_key,
                    label=label,
                    status="pending",
                    created_at=now,
                )
            )
        audit_service.write_audit(
            db,
            audit_service.ACTION_CRAWL_START,
            actor_type="admin",
            actor_id=getattr(admin, "id", None),
            actor_username=getattr(admin, "username", None),
            target_type="crawl_task",
            target_id=task_id,
            detail={
                "target_schools": targets,
                "source_flags": {"baoyanwang": bool(include_baoyanwang), "suda_colleges": bool(include_suda_colleges)},
                "max_candidates": limit,
            },
        )
        db.commit()
    except AppError:
        raise
    except Exception:
        db.rollback()
        _release_slot(task_id)
        raise
    thread = threading.Thread(target=_run_task_thread, args=(task_id,), daemon=True, name=f"crawl-{task_id[:8]}")
    try:
        thread.start()
    except Exception:  # noqa: BLE001
        _release_slot(task_id)
        task = db.get(CrawlTask, task_id)
        if task is not None:
            task.status = "failed"
            task.error_code = "thread_start_failed"
            task.error_message = "抓取任务线程启动失败，旧数据已保留，请重试"
            task.finished_at = utcnow()
            task.updated_at = utcnow()
            db.commit()
        raise AppError(500, "crawl_start_failed", "抓取任务启动失败，请稍后重试")
    return {"task_id": task_id, "status": "pending"}


def _run_task_thread(task_id: str) -> None:
    session = get_session_factory()()
    try:
        run_task(session, task_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("抓取任务后台执行异常（%s）", type(exc).__name__)
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        _release_slot(task_id)


def _get_steps(session: Session, task_id: str) -> dict[str, CrawlStep]:
    rows = session.scalars(select(CrawlStep).where(CrawlStep.task_id == task_id).order_by(CrawlStep.sequence.asc())).all()
    return {row.step_key: row for row in rows}


def _start_step(session: Session, task: CrawlTask, step: CrawlStep | None, percent: int) -> None:
    if step is not None:
        step.status = "running"
        step.started_at = step.started_at or utcnow()
        step.detail = None
    task.status = "running"
    task.current_phase = PHASE_STEPS[[i for i, x in enumerate(PHASE_STEPS) if x[1] == step.step_key][0]][0] if step else task.current_phase
    task.progress_percent = max(int(task.progress_percent or 0), max(0, min(99, percent)))
    task.updated_at = utcnow()
    session.commit()


def _finish_step(
    session: Session,
    task: CrawlTask,
    step: CrawlStep | None,
    status: str,
    detail: str,
    percent: int,
    *,
    commit: bool = True,
) -> None:
    now = utcnow()
    if step is not None:
        step.status = status
        step.detail = _redact(detail)
        step.finished_at = now
        task.current_phase = step.phase
    task.progress_percent = max(int(task.progress_percent or 0), max(0, min(100, percent)))
    task.updated_at = now
    if commit:
        session.commit()


def _is_cancel_requested(session: Session, task_id: str) -> bool:
    session.expire_all()
    task = session.get(CrawlTask, task_id)
    return bool(task is not None and task.cancel_requested)


def _mark_cancelled(session: Session, task_id: str) -> None:
    session.expire_all()
    task = session.get(CrawlTask, task_id)
    if task is None:
        return
    now = utcnow()
    task.status = "cancelled"
    task.finished_at = now
    task.updated_at = now
    task.summary = "抓取任务已取消，历史已公开数据保持不变；未核验通过或未发布的候选不会公开。"
    for step in session.scalars(select(CrawlStep).where(CrawlStep.task_id == task_id)).all():
        if step.status in ("pending", "running"):
            was_running = step.status == "running"
            step.status = "cancelled"
            if was_running:
                step.finished_at = now
            step.detail = step.detail or "任务已取消"
    task.counts_json = compute_counts(session, task_id)
    session.commit()


def run_task(session: Session, task_id: str) -> None:
    """同步执行抓取任务（供后台线程与测试直接调用），结束后释放单飞槽位。"""

    try:
        _run_task_inner(session, task_id)
    finally:
        _release_slot(task_id)


def _run_task_inner(session: Session, task_id: str) -> None:
    """抓取任务主体：所有失败/取消均保留旧公开数据。"""

    task = session.get(CrawlTask, task_id)
    if task is None:
        return
    if task.status not in ("pending", "running"):
        return
    task.status = "running"
    task.started_at = task.started_at or utcnow()
    task.updated_at = utcnow()
    session.commit()
    steps = _get_steps(session, task_id)
    links_by_candidate_id: dict[str, list[str]] = {}
    source_success = False
    try:
        settings = get_effective_settings()
        flags = task.source_flags or {}
        max_candidates = int(flags.get("max_candidates") or getattr(settings, "crawl_max_candidates", 30) or 30)
        targets = list(task.target_schools or [])

        # ---------- prepare ----------
        step = steps.get("prepare/config")
        _start_step(session, task, step, 2)
        if _is_cancel_requested(session, task_id):
            _mark_cancelled(session, task_id)
            return
        if not getattr(settings, "crawl_enabled", True):
            _finish_step(session, task, step, "failed", "一键抓取更新已关闭（CRAWL_ENABLED=false），未执行抓取", 10)
            _fail_task(session, task_id, "crawl_disabled", "一键抓取更新已关闭，旧数据已保留", 10)
            return
        if not targets:
            _finish_step(session, task, step, "failed", "未提供目标院校，已中止抓取", 10)
            _fail_task(session, task_id, "target_schools_required", "未提供目标院校，旧数据已保留", 10)
            return
        sources_text = []
        if flags.get("baoyanwang", True):
            sources_text.append("保研信息网")
        if flags.get("suda_colleges", True):
            sources_text.append("苏大各学院官网")
        _finish_step(
            session,
            task,
            step,
            "success",
            f"目标院校：{'、'.join(targets)}；来源：{'、'.join(sources_text) or '未选择'}；最大候选数：{max_candidates}",
            10,
        )

        # ---------- source_baoyanwang ----------
        step = steps.get("baoyanwang/fetch")
        baoyanwang_candidates: list[dict[str, Any]] = []
        if not flags.get("baoyanwang", True):
            _finish_step(session, task, step, "skipped", "未选择保研信息网来源", 25)
        elif not getattr(settings, "baoyanwang_configured", False):
            _finish_step(
                session,
                task,
                step,
                "skipped",
                "未配置保研信息网凭证：请在服务器环境变量设置 BAOYANWANG_COOKIE 或 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD；未绕过登录与验证码",
                25,
            )
        else:
            _start_step(session, task, step, 12)
            if _is_cancel_requested(session, task_id):
                _mark_cancelled(session, task_id)
                return
            try:
                res = crawl_source_service.fetch_baoyanwang_candidates(
                    settings, targets, max_candidates=max_candidates
                )
                baoyanwang_candidates = list(res.get("candidates") or [])
                source_success = True
                _finish_step(
                    session,
                    task,
                    step,
                    "success",
                    f"已拉取保研信息网条目 {int(res.get('fetched') or 0)} 条，筛选目标院校推免候选 {len(baoyanwang_candidates)} 条",
                    25,
                )
            except BaoyanwangError as exc:
                detail = f"保研信息网抓取中止（{exc.code}）：{exc.hint or exc.message}；旧数据已保留"
                status = "skipped" if exc.code in {
                    "credential_missing",
                    "captcha_required",
                    "login_expired",
                    "rate_limited",
                    "insecure_transport",
                } else "failed"
                _finish_step(session, task, step, status, detail, 25)
            except Exception as exc:  # noqa: BLE001
                _finish_step(
                    session,
                    task,
                    step,
                    "failed",
                    f"保研信息网抓取失败（{type(exc).__name__}），旧数据已保留，请稍后重试",
                    25,
                )

        # ---------- source_suda ----------
        step = steps.get("suda/colleges")
        suda_candidates: list[dict[str, Any]] = []
        if not flags.get("suda_colleges", True):
            _finish_step(session, task, step, "skipped", "未选择苏大各学院官网来源", 40)
        else:
            _start_step(session, task, step, 27)
            if _is_cancel_requested(session, task_id):
                _mark_cancelled(session, task_id)
                return
            sites = crawl_verification_service.get_college_sites(settings)
            if not sites:
                _finish_step(session, task, step, "skipped", "未配置苏大各学院官网入口，未编造任何链接", 40)
            else:
                try:
                    res = crawl_source_service.discover_suda_candidates(
                        settings, targets, sites=sites, max_candidates=max_candidates
                    )
                    suda_candidates = list(res.get("candidates") or [])
                    site_results = list(res.get("site_results") or [])
                    any_success = any(item.get("status") == "success" for item in site_results)
                    details = "；".join(
                        f"{item.get('name')}：{item.get('status')}（{item.get('detail')}）" for item in site_results[:8]
                    )
                    if any_success:
                        source_success = True
                        _finish_step(
                            session,
                            task,
                            step,
                            "success",
                            f"检查 {len(site_results)} 个学院入口，发现候选 {len(suda_candidates)} 条；{details}",
                            40,
                        )
                    else:
                        status = "skipped" if site_results and all(i.get("status") == "skipped" for i in site_results) else "failed"
                        _finish_step(
                            session,
                            task,
                            step,
                            status,
                            f"苏大各学院官网未取得可用页面（{details or '无有效入口'}），旧数据已保留",
                            40,
                        )
                except Exception as exc:  # noqa: BLE001
                    _finish_step(
                        session,
                        task,
                        step,
                        "failed",
                        f"苏大各学院官网抓取失败（{type(exc).__name__}），旧数据已保留",
                        40,
                    )

        if _is_cancel_requested(session, task_id):
            _mark_cancelled(session, task_id)
            return

        # ---------- 持久化候选（仅新表） ----------
        combined = baoyanwang_candidates + suda_candidates
        seen_urls: set[str] = set()
        created_rows: list[CrawlCandidate] = []
        for item in combined:
            candidate_url = str(item.get("candidate_url") or "").strip()
            if not candidate_url:
                continue
            key = normalize_url_key(candidate_url)
            if key in seen_urls:
                continue
            seen_urls.add(key)
            row = CrawlCandidate(
                task_id=task_id,
                source_type=str(item.get("source_type") or "manual"),
                source_name=str(item.get("source_name") or "")[:128],
                source_url=str(item.get("source_url") or candidate_url)[:512],
                candidate_url=candidate_url[:512],
                title=str(item.get("title") or "推免政策信息")[:256],
                school=(str(item["school"])[:128] if item.get("school") else None),
                college=(str(item["college"])[:128] if item.get("college") else None),
                applicable_year=item.get("applicable_year"),
                policy_type=str(item.get("policy_type") or "other")[:32],
                published_date=(str(item["published_date"])[:32] if item.get("published_date") else None),
                summary=(str(item.get("summary") or "")[:2000] or None),
                content_excerpt=(str(item.get("content_excerpt") or "")[:4000] or None),
                extracted_by="rule",
                status="pending",
                verification_json={},
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(row)
            created_rows.append(row)
            if len(created_rows) >= max_candidates:
                break
        session.flush()
        for row in created_rows:
            links_by_candidate_id[row.id] = list(
                next(
                    (
                        item.get("source_page_links") or []
                        for item in combined
                        if normalize_url_key(str(item.get("candidate_url") or "")) == normalize_url_key(row.candidate_url)
                    ),
                    [],
                )
            )
        task.counts_json = compute_counts(session, task_id)
        task.updated_at = utcnow()
        session.commit()

        # ---------- extract ----------
        step = steps.get("extract/llm")
        _start_step(session, task, step, 42)
        rows = list(
            session.scalars(
                select(CrawlCandidate).where(CrawlCandidate.task_id == task_id).order_by(CrawlCandidate.created_at.asc())
            ).all()
        )
        llm_count = 0
        rule_count = 0
        total_rows = len(rows)
        for index, row in enumerate(rows):
            if _is_cancel_requested(session, task_id):
                _mark_cancelled(session, task_id)
                return
            candidate_dict = _candidate_to_dict(row)
            extracted = crawl_verification_service.extract_candidate(candidate_dict, settings)
            _apply_extracted(row, extracted, overwrite_fields=True)
            if extracted.get("extracted_by") == "llm":
                llm_count += 1
            else:
                rule_count += 1
            row.updated_at = utcnow()
            task.progress_percent = max(int(task.progress_percent or 0), 42 + int(13 * (index + 1) / max(1, total_rows)))
            task.current_phase = "extract"
            task.updated_at = utcnow()
            session.commit()
        _finish_step(
            session,
            task,
            step,
            "success",
            f"已识别归纳 {total_rows} 条候选（大模型 {llm_count} 条，规则降级 {rule_count} 条）",
            55,
        )

        # ---------- verify ----------
        step = steps.get("verify/candidates")
        _start_step(session, task, step, 57)
        rows = list(
            session.scalars(
                select(CrawlCandidate).where(CrawlCandidate.task_id == task_id).order_by(CrawlCandidate.created_at.asc())
            ).all()
        )
        total_rows = len(rows)
        passed_count = 0
        rejected_count = 0
        for index, row in enumerate(rows):
            if _is_cancel_requested(session, task_id):
                _mark_cancelled(session, task_id)
                return
            row.status = "verifying"
            row.updated_at = utcnow()
            session.commit()
            candidate_dict = _candidate_to_dict(row)
            result = crawl_verification_service.verify_candidate(
                candidate_dict,
                settings,
                source_page_links=links_by_candidate_id.get(row.id, []),
                use_llm=True,
            )
            row.verification_json = result.get("verification") or {}
            if result.get("passed"):
                row.status = "verified"
                row.failure_reason = None
                extracted = result.get("extracted") or {}
                if extracted:
                    _apply_extracted(row, extracted, overwrite_fields=True)
                    if extracted.get("content_excerpt"):
                        row.content_excerpt = str(extracted["content_excerpt"])[:4000]
                passed_count += 1
            else:
                row.status = "rejected"
                row.failure_reason = _redact(result.get("failure_reason") or "核验未通过")
                rejected_count += 1
            row.updated_at = utcnow()
            task.progress_percent = max(int(task.progress_percent or 0), 57 + int(33 * (index + 1) / max(1, total_rows)))
            task.current_phase = "verify"
            task.updated_at = utcnow()
            task.counts_json = compute_counts(session, task_id)
            session.commit()
        _finish_step(
            session,
            task,
            step,
            "success",
            f"核验完成：通过 {passed_count} 条，未通过 {rejected_count} 条；未通过候选不会公开",
            90,
        )
        audit_service.write_audit(
            session,
            audit_service.ACTION_CRAWL_VERIFY,
            actor_type="system",
            actor_id=task.operator_admin_id,
            target_type="crawl_task",
            target_id=task_id,
            detail={"passed": passed_count, "rejected": rejected_count, "total": total_rows},
        )
        session.commit()

        # ---------- publish ----------
        step = steps.get("publish/curated")
        if _is_cancel_requested(session, task_id):
            _mark_cancelled(session, task_id)
            return
        if not source_success:
            _finish_step(session, task, step, "skipped", "无可用抓取来源，未执行发布，旧数据已保留", 90)
            _fail_task(
                session,
                task_id,
                "sources_unavailable",
                "所有抓取来源均未成功或未配置可用来源，未修改任何公开数据，旧数据已保留",
                90,
            )
            return
        verified_rows = list(
            session.scalars(
                select(CrawlCandidate)
                .where(CrawlCandidate.task_id == task_id, CrawlCandidate.status == "verified")
                .order_by(CrawlCandidate.created_at.asc())
            ).all()
        )
        if not verified_rows:
            _finish_step(session, task, step, "success", "没有通过全部核验的候选，未修改任何公开数据", 100)
            now = utcnow()
            task.status = "success"
            task.summary = (
                f"抓取完成：候选 {total_rows} 条，核验通过 0 条；未公开任何新链接，既有公开数据保持不变。"
            )
            task.finished_at = now
            task.updated_at = now
            task.current_phase = "publish"
            task.progress_percent = 100
            task.counts_json = compute_counts(session, task_id)
            audit_service.write_audit(
                session,
                audit_service.ACTION_CRAWL_PUBLISH,
                actor_type="system",
                actor_id=task.operator_admin_id,
                target_type="crawl_task",
                target_id=task_id,
                detail={"published": 0, "existing": 0, "skipped": 0, "entries": 0},
            )
            session.commit()
            return
        _start_step(session, task, step, 92)
        if _is_cancel_requested(session, task_id):
            session.rollback()
            _mark_cancelled(session, task_id)
            return
        try:
            stats = _publish_in_session(
                session,
                verified_rows,
                task_id=task_id,
                actor_id=task.operator_admin_id,
                actor_username=None,
            )
            audit_service.write_audit(
                session,
                audit_service.ACTION_CRAWL_PUBLISH,
                actor_type="system",
                actor_id=task.operator_admin_id,
                target_type="crawl_task",
                target_id=task_id,
                detail={
                    "published": int(stats.get("published") or 0),
                    "existing": int(stats.get("existing") or 0),
                    "skipped": int(stats.get("skipped") or 0),
                    "entries": int(stats.get("entries") or 0),
                },
            )
            now = utcnow()
            session.flush()
            task.counts_json = compute_counts(session, task_id)
            _finish_step(
                session,
                task,
                step,
                "success",
                f"已公开 {int(stats.get('published') or 0) + int(stats.get('existing') or 0)} 条核验通过的链接，"
                f"写入/更新知识条目 {int(stats.get('entries') or 0)} 条；未通过核验的候选未公开",
                100,
                commit=False,
            )
            task.status = "success"
            task.error_code = None
            task.error_message = None
            task.current_phase = "publish"
            task.progress_percent = 100
            task.finished_at = now
            task.summary = (
                f"抓取完成：候选 {total_rows} 条，核验通过 {passed_count} 条，"
                f"公开 {int(stats.get('published') or 0) + int(stats.get('existing') or 0)} 条，"
                f"知识条目 {int(stats.get('entries') or 0)} 条；未核验通过的内容不公开。"
            )
            task.updated_at = now
            session.commit()
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            logger.warning("抓取发布事务失败，已回滚（%s）", type(exc).__name__)
            _fail_task(
                session,
                task_id,
                "publish_failed",
                "发布到公开库失败，事务已回滚，既有公开数据保持不变，请稍后重试",
                90,
                step_key="publish/curated",
            )
            return
    except Exception as exc:  # noqa: BLE001
        logger.warning("抓取任务执行异常（%s）", type(exc).__name__)
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        try:
            _fail_task(session, task_id, "crawl_failed", "抓取任务执行异常，旧数据已保留，请稍后重试", 0)
        except Exception:  # noqa: BLE001
            session.rollback()


def _fail_task(
    session: Session,
    task_id: str,
    error_code: str,
    error_message: str,
    progress: int,
    *,
    step_key: str | None = None,
) -> None:
    session.expire_all()
    task = session.get(CrawlTask, task_id)
    if task is None:
        return
    now = utcnow()
    task.status = "failed"
    task.error_code = error_code
    task.error_message = _redact(error_message)
    task.summary = _redact(f"抓取失败：{error_message}") or ""
    task.finished_at = now
    task.updated_at = now
    task.progress_percent = max(int(task.progress_percent or 0), max(0, min(99, progress)))
    for step in session.scalars(select(CrawlStep).where(CrawlStep.task_id == task_id)).all():
        if step_key and step.step_key == step_key and step.status in ("running", "pending"):
            step.status = "failed"
            step.detail = _redact(error_message)
            step.finished_at = now
        elif step.status in ("pending", "running"):
            step.status = "failed" if step.status == "running" else "cancelled"
            step.detail = step.detail or "任务失败，未继续执行"
            if step.status == "failed":
                step.finished_at = now
    task.counts_json = compute_counts(session, task_id)
    session.commit()


def _candidate_to_dict(row: CrawlCandidate) -> dict[str, Any]:
    return {
        "id": row.id,
        "source_type": row.source_type,
        "source_name": row.source_name,
        "source_url": row.source_url,
        "candidate_url": row.candidate_url,
        "title": row.title,
        "school": row.school,
        "college": row.college,
        "applicable_year": row.applicable_year,
        "policy_type": row.policy_type,
        "published_date": row.published_date,
        "summary": row.summary,
        "content_excerpt": row.content_excerpt,
    }


def _apply_extracted(row: CrawlCandidate, extracted: dict[str, Any], *, overwrite_fields: bool = True) -> None:
    if not isinstance(extracted, dict):
        return
    if extracted.get("title") and overwrite_fields:
        row.title = str(extracted["title"])[:256]
    for key in ("school", "college"):
        value = extracted.get(key)
        if isinstance(value, str) and value.strip() and (overwrite_fields or not getattr(row, key)):
            setattr(row, key, value.strip()[:128])
    year_value = extracted.get("applicable_year")
    if year_value is not None and (overwrite_fields or row.applicable_year is None):
        try:
            year_int = int(year_value)
            if 2000 <= year_int <= 2250:
                row.applicable_year = year_int
        except (TypeError, ValueError):
            pass
    if extracted.get("published_date") and (overwrite_fields or not row.published_date):
        row.published_date = str(extracted["published_date"])[:32]
    if extracted.get("policy_type") in {"transfer_policy", "college_policy", "other"} and overwrite_fields:
        row.policy_type = extracted["policy_type"]
    if extracted.get("summary") and (overwrite_fields or not row.summary):
        row.summary = str(extracted["summary"])[:2000]
    if extracted.get("content_excerpt") and overwrite_fields:
        row.content_excerpt = str(extracted["content_excerpt"])[:4000]
    if extracted.get("extracted_by") in {"llm", "rule"}:
        row.extracted_by = extracted["extracted_by"]
    if extracted.get("llm_model"):
        row.llm_model = str(extracted["llm_model"])[:128]


def _tags_for_candidate(candidate: CrawlCandidate) -> list[str]:
    tags = ["保研政策", "推免"]
    if candidate.policy_type == "college_policy":
        tags.append(crawl_source_service.POLICY_TAG_COLLEGE)
    elif candidate.policy_type == "transfer_policy":
        tags.append(crawl_source_service.POLICY_TAG_TRANSFER)
    if candidate.school and candidate.school not in tags:
        tags.append(candidate.school[:64])
    if candidate.college and candidate.college not in tags:
        tags.append(candidate.college[:64])
    if candidate.source_type == "suda_college" and "苏州大学" not in tags:
        tags.append("苏州大学")
    return tags[:20]


def _publish_in_session(
    session: Session,
    candidates: list[CrawlCandidate],
    *,
    task_id: str | None,
    actor_id: str | None,
    actor_username: str | None = None,
) -> dict[str, int]:
    """在调用方事务内把核验通过的候选写入公开表；不覆盖人工 offline/hidden，不重复插入。"""

    stats = {"published": 0, "existing": 0, "skipped": 0, "entries": 0}
    now = utcnow()
    today = now.strftime("%Y-%m-%d")
    for cand in candidates:
        url = cand.candidate_url
        created_by = "admin_manual" if cand.source_type == "manual" else f"crawl:{task_id or 'manual'}"
        existing_link = session.scalar(select(CuratedLink).where(CuratedLink.url == url))
        link: CuratedLink
        if existing_link is not None:
            cand.curated_link_id = existing_link.id
            if existing_link.display_status != "visible":
                cand.status = "discarded"
                cand.failure_reason = "已存在同链接且为人工隐藏/下架状态，未自动公开"
                cand.updated_at = now
                stats["skipped"] += 1
                continue
            if existing_link.created_by and str(existing_link.created_by).startswith("crawl:"):
                existing_link.title = (cand.title or existing_link.title)[:256]
                existing_link.source_name = (cand.source_name or existing_link.source_name)[:128]
                existing_link.source_note = f"来源页：{cand.source_url or url}"[:1000]
                existing_link.applicable_year = cand.applicable_year or existing_link.applicable_year
                existing_link.updated_date = cand.published_date or existing_link.updated_date or today
                existing_link.credibility = "official_verified"
                existing_link.note = (
                    f"经 URL 安全/可访问性/官方域名/内容匹配核验通过；抓取任务 {task_id or 'manual'}"
                )[:1000]
                existing_link.tags = _tags_for_candidate(cand)
                existing_link.updated_by = created_by
                existing_link.updated_at = now
                stats["published"] += 1
            else:
                stats["existing"] += 1
            cand.status = "published"
            cand.failure_reason = None
            cand.updated_at = now
            link = existing_link
        else:
            link = CuratedLink(
                title=(cand.title or "推免政策信息")[:256],
                url=url,
                source_name=(cand.source_name or "抓取来源")[:128],
                source_note=f"来源页：{cand.source_url or url}",
                applicable_year=cand.applicable_year,
                updated_date=cand.published_date or today,
                credibility="official_verified",
                note=f"经 URL 安全/可访问性/官方域名/内容匹配核验通过；抓取任务 {task_id or 'manual'}",
                tags=_tags_for_candidate(cand),
                access_status="public",
                display_status="visible",
                created_by=created_by,
                updated_by=created_by,
                created_at=now,
                updated_at=now,
            )
            session.add(link)
            session.flush()
            cand.curated_link_id = link.id
            cand.status = "published"
            cand.failure_reason = None
            cand.updated_at = now
            stats["published"] += 1

        summary_text = (cand.summary or cand.title or "").strip()
        if not summary_text:
            continue
        external_id = f"crawl:{cand.id}"
        entry = session.scalar(
            select(KnowledgeEntry).where(
                KnowledgeEntry.external_id == external_id,
                KnowledgeEntry.source_id.is_(None),
            )
        )
        content_text = "\n".join(
            part for part in [summary_text, (cand.content_excerpt or "").strip()] if part
        )[:8000]
        if entry is not None:
            cand.entry_id = entry.id
            if entry.deleted_at is not None or entry.display_status != "visible":
                # 人工下架/隐藏条目不自动恢复
                continue
            entry.title = (cand.title or entry.title)[:256]
            entry.summary = summary_text[:2000]
            entry.content = content_text
            entry.school = cand.school or entry.school
            entry.college = cand.college or entry.college
            entry.source_url = url
            entry.source_name = cand.source_name or entry.source_name
            entry.applicable_year = cand.applicable_year or entry.applicable_year
            entry.credibility = "official_verified"
            entry.confidence_note = "来自官方/指定来源抓取并经四类核验；由大模型/规则归纳"
            entry.tags = _tags_for_candidate(cand)
            entry.fetched_at = now
            entry.updated_at = now
            stats["entries"] += 1
        else:
            entry = KnowledgeEntry(
                source_id=None,
                external_id=external_id,
                entry_type="policy",
                title=(cand.title or "推免政策信息")[:256],
                summary=summary_text[:2000],
                content=content_text,
                school=cand.school,
                college=cand.college,
                source_url=url,
                source_name=cand.source_name,
                applicable_year=cand.applicable_year,
                fetched_at=now,
                credibility="official_verified",
                confidence_note="来自官方/指定来源抓取并经四类核验；由大模型/规则归纳",
                tags=_tags_for_candidate(cand),
                display_status="visible",
                created_at=now,
                updated_at=now,
            )
            session.add(entry)
            session.flush()
            cand.entry_id = entry.id
            stats["entries"] += 1
    return stats


def create_manual_candidate(
    db: Session,
    *,
    admin: Any,
    title: str,
    url: str,
    source_name: str,
    school: str | None = None,
    college: str | None = None,
    applicable_year: int | None = None,
    policy_type: str | None = None,
    note: str | None = None,
) -> CrawlCandidate:
    """管理员手动新增候选链接：初步 URL 安全校验、查重、写审计，并立即执行四类核验。"""

    normalized_title = str(title or "").strip()
    if not normalized_title or len(normalized_title) > 250:
        raise AppError(422, "validation_error", "标题不能为空且不超过 250 字符")
    normalized_source = str(source_name or "").strip()
    if not normalized_source or len(normalized_source) > 120:
        raise AppError(422, "validation_error", "来源名称不能为空且不超过 120 字符")
    normalized_url = str(url or "").strip()
    safety = crawl_verification_service.basic_url_safety(normalized_url)
    if not safety["passed"]:
        raise AppError(422, "invalid_url", safety["reason"])
    if applicable_year is not None and not 2000 <= int(applicable_year) <= 2100:
        raise AppError(422, "invalid_year", "applicable_year 需为 2000-2100 的整数年份")
    if policy_type not in (None, "transfer_policy", "college_policy", "other"):
        raise AppError(422, "validation_error", "policy_type 仅允许 transfer_policy / college_policy / other")
    existing_link = db.scalar(select(CuratedLink).where(CuratedLink.url == normalized_url))
    if existing_link is not None and existing_link.display_status != "offline":
        raise AppError(409, "url_exists", "该链接已存在于精选链接中，无需重复新增")
    existing_candidate = db.scalar(
        select(CrawlCandidate.id).where(CrawlCandidate.candidate_url == normalized_url).limit(1)
    )
    if existing_candidate is not None:
        raise AppError(409, "candidate_exists", "该链接已存在于抓取候选中，可在候选列表查看核验结果")
    now = utcnow()
    candidate = CrawlCandidate(
        task_id=None,
        source_type="manual",
        source_name=normalized_source[:128],
        source_url=normalized_url[:512],
        candidate_url=normalized_url[:512],
        title=normalized_title[:256],
        school=(str(school).strip()[:128] if school and str(school).strip() else None),
        college=(str(college).strip()[:128] if college and str(college).strip() else None),
        applicable_year=int(applicable_year) if applicable_year is not None else None,
        policy_type=policy_type or "transfer_policy",
        published_date=None,
        summary=(str(note).strip()[:2000] if note and str(note).strip() else None),
        content_excerpt=None,
        extracted_by="rule",
        status="pending",
        verification_json={},
        created_by_admin_id=getattr(admin, "id", None),
        created_at=now,
        updated_at=now,
    )
    db.add(candidate)
    db.flush()
    audit_service.write_audit(
        db,
        audit_service.ACTION_CRAWL_CANDIDATE_CREATE,
        actor_type="admin",
        actor_id=getattr(admin, "id", None),
        actor_username=getattr(admin, "username", None),
        target_type="crawl_candidate",
        target_id=candidate.id,
        detail={"title": candidate.title, "url": candidate.candidate_url, "source_name": candidate.source_name},
    )
    db.commit()
    return verify_and_publish_candidate(db, candidate, admin=admin)


def verify_and_publish_candidate(
    db: Session,
    candidate: CrawlCandidate,
    *,
    admin: Any | None = None,
    settings: Any | None = None,
) -> CrawlCandidate:
    """对单个未发布候选重新执行四类核验，通过后在单事务内发布，失败保持 rejected。"""

    settings = settings or get_effective_settings()
    candidate.status = "verifying"
    candidate.updated_at = utcnow()
    db.commit()
    candidate_dict = _candidate_to_dict(candidate)
    try:
        result = crawl_verification_service.verify_candidate(
            candidate_dict, settings, source_page_links=[], use_llm=True
        )
    except Exception:  # noqa: BLE001
        db.rollback()
        candidate = db.get(CrawlCandidate, candidate.id)
        if candidate is None:
            raise
        candidate.status = "rejected"
        candidate.failure_reason = "核验过程异常，未公开"
        candidate.updated_at = utcnow()
        db.commit()
        return candidate
    candidate.verification_json = result.get("verification") or {}
    audit_service.write_audit(
        db,
        audit_service.ACTION_CRAWL_VERIFY,
        actor_type="admin" if admin is not None else "system",
        actor_id=getattr(admin, "id", None) if admin is not None else candidate.created_by_admin_id,
        actor_username=getattr(admin, "username", None) if admin is not None else None,
        target_type="crawl_candidate",
        target_id=candidate.id,
        detail={
            "candidate_id": candidate.id,
            "passed": bool(result.get("passed")),
            "failure_reason": result.get("failure_reason") or "",
        },
    )
    if not result.get("passed"):
        candidate.status = "rejected"
        candidate.failure_reason = _redact(result.get("failure_reason") or "核验未通过")
        candidate.updated_at = utcnow()
        db.commit()
        db.refresh(candidate)
        return candidate
    extracted = result.get("extracted") or {}
    if extracted:
        _apply_extracted(candidate, extracted, overwrite_fields=True)
        if extracted.get("content_excerpt"):
            candidate.content_excerpt = str(extracted["content_excerpt"])[:4000]
    candidate.status = "verified"
    candidate.failure_reason = None
    candidate.updated_at = utcnow()
    db.commit()
    try:
        stats = _publish_in_session(
            db,
            [candidate],
            task_id=None,
            actor_id=getattr(admin, "id", None) if admin is not None else candidate.created_by_admin_id,
            actor_username=getattr(admin, "username", None) if admin is not None else None,
        )
        audit_service.write_audit(
            db,
            audit_service.ACTION_CRAWL_PUBLISH,
            actor_type="admin" if admin is not None else "system",
            actor_id=getattr(admin, "id", None) if admin is not None else candidate.created_by_admin_id,
            actor_username=getattr(admin, "username", None) if admin is not None else None,
            target_type="crawl_candidate",
            target_id=candidate.id,
            detail={
                "candidate_id": candidate.id,
                "url": candidate.candidate_url,
                "published": int(stats.get("published") or 0),
                "existing": int(stats.get("existing") or 0),
                "skipped": int(stats.get("skipped") or 0),
                "entries": int(stats.get("entries") or 0),
            },
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        candidate = db.get(CrawlCandidate, candidate.id)
        if candidate is not None:
            candidate.status = "verified"
            candidate.failure_reason = "发布事务失败，旧数据已保留，可稍后重试"
            candidate.updated_at = utcnow()
            db.commit()
    db.refresh(candidate)
    return candidate


def list_tasks(db: Session, *, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    total = int(db.scalar(select(func.count()).select_from(CrawlTask)) or 0)
    rows = db.scalars(
        select(CrawlTask)
        .order_by(CrawlTask.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [serialize_task(row, compute_counts(db, row.id)) for row in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_task_detail(db: Session, task_id: str) -> dict[str, Any]:
    task = db.get(CrawlTask, task_id)
    if task is None:
        raise AppError(404, "crawl_task_not_found", "抓取任务不存在")
    steps = db.scalars(select(CrawlStep).where(CrawlStep.task_id == task_id).order_by(CrawlStep.sequence.asc())).all()
    candidates = db.scalars(
        select(CrawlCandidate).where(CrawlCandidate.task_id == task_id).order_by(CrawlCandidate.created_at.asc())
    ).all()
    counts = compute_counts(db, task_id)
    return {
        "task": serialize_task(task, counts),
        "steps": [serialize_step(step) for step in steps],
        "candidates": [serialize_candidate(cand) for cand in candidates],
    }


def get_task_progress(db: Session, task_id: str) -> dict[str, Any]:
    task = db.get(CrawlTask, task_id)
    if task is None:
        raise AppError(404, "crawl_task_not_found", "抓取任务不存在")
    steps = db.scalars(select(CrawlStep).where(CrawlStep.task_id == task_id).order_by(CrawlStep.sequence.asc())).all()
    counts = compute_counts(db, task_id)
    return {
        "task_id": task.id,
        "status": task.status,
        "progress_percent": int(task.progress_percent or 0),
        "current_phase": task.current_phase,
        "counts": counts,
        "steps": [
            {
                "sequence": step.sequence,
                "phase": step.phase,
                "step_key": step.step_key,
                "label": step.label,
                "status": step.status,
                "detail": _redact(step.detail),
                "started_at": _iso(step.started_at),
                "finished_at": _iso(step.finished_at),
            }
            for step in steps
        ],
        "updated_at": _iso(task.updated_at),
    }


def cancel_task(db: Session, *, task_id: str, admin: Any) -> dict[str, Any]:
    task = db.get(CrawlTask, task_id)
    if task is None:
        raise AppError(404, "crawl_task_not_found", "抓取任务不存在")
    if task.status not in ("pending", "running"):
        raise AppError(409, "crawl_not_running", "该抓取任务当前不在运行中，无法取消")
    task.cancel_requested = True
    task.updated_at = utcnow()
    response_status = "cancelling"
    if task.status == "pending":
        _mark_cancelled(db, task_id)
        _release_slot(task_id)
        response_status = "cancelled"
    audit_service.write_audit(
        db,
        audit_service.ACTION_CRAWL_CANCEL,
        actor_type="admin",
        actor_id=getattr(admin, "id", None),
        actor_username=getattr(admin, "username", None),
        target_type="crawl_task",
        target_id=task_id,
        detail={"status": response_status},
    )
    db.commit()
    return {"ok": True, "task_id": task_id, "status": response_status}


def list_candidates(
    db: Session,
    *,
    status: str | None = None,
    source_type: str | None = None,
    task_id: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    stmt = select(CrawlCandidate)
    count_stmt = select(func.count()).select_from(CrawlCandidate)
    conditions = []
    if status:
        conditions.append(CrawlCandidate.status == status)
    if source_type:
        conditions.append(CrawlCandidate.source_type == source_type)
    if task_id:
        conditions.append(CrawlCandidate.task_id == task_id)
    if q:
        keyword = f"%{q.strip().lower()}%"
        conditions.append(
            func.lower(CrawlCandidate.title).like(keyword)
            | func.lower(CrawlCandidate.source_name).like(keyword)
            | func.lower(CrawlCandidate.candidate_url).like(keyword)
            | func.lower(func.coalesce(CrawlCandidate.school, "")).like(keyword)
            | func.lower(func.coalesce(CrawlCandidate.college, "")).like(keyword)
        )
    if conditions:
        stmt = stmt.where(*conditions)
        count_stmt = count_stmt.where(*conditions)
    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(CrawlCandidate.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "items": [serialize_candidate(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def save_candidate_from_model(
    db: Session, candidate: CrawlCandidate, *, admin: Any | None = None, settings: Any | None = None
) -> CrawlCandidate:
    """供路由调用：重新核验未发布候选（不存在/已发布校验在路由层完成）。"""

    return verify_and_publish_candidate(db, candidate, admin=admin, settings=settings)


def recover_interrupted_tasks() -> int:
    """服务启动恢复：将遗留 pending/running 任务标记为 failed（不自动重跑，旧数据保留）。"""

    session = get_session_factory()()
    try:
        tasks = list(
            session.scalars(
                select(CrawlTask).where(CrawlTask.status.in_(("pending", "running")))
            ).all()
        )
        now = utcnow()
        for task in tasks:
            task.status = "failed"
            task.error_code = "interrupted"
            task.error_message = "服务重启导致任务中断，旧数据已保留，请人工重试"
            task.summary = "服务重启导致任务中断，旧数据已保留，请人工重试"
            task.finished_at = now
            task.updated_at = now
            for step in session.scalars(select(CrawlStep).where(CrawlStep.task_id == task.id)).all():
                if step.status == "running":
                    step.status = "failed"
                    step.detail = "服务重启导致任务中断"
                    step.finished_at = now
                elif step.status == "pending":
                    step.status = "cancelled"
                    step.detail = step.detail or "服务重启导致任务中断"
            task.counts_json = compute_counts(session, task.id)
        if tasks:
            session.commit()
        return len(tasks)
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.warning("恢复遗留抓取任务失败，已忽略")
        return 0
    finally:
        session.close()
