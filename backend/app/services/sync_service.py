"""同步编排服务：手动/定时/重试同步、单飞锁、成功才写入缓存、失败保留旧数据并记录可读原因。

核心一致性规则（对应 DESIGN.md 3.4.3 与 3.5）：
- 每次同步先创建 `SyncRecord(running)` 并单独提交，保证失败也能留痕；
- 外部拉取与解析全部成功后，才在单个数据库事务内批量 upsert 条目并执行“缺失记录下架”；
- 任一失败（凭证缺失、无权限、网络/超时、限流、验证码、页面结构变化、解析失败）只更新
  `SyncRecord` 与 `KnowledgeSource.last_error_*`，**不修改任何既有条目**，因此旧缓存始终可用；
- 同一数据源使用进程内单飞锁，并发触发返回 409 `sync_in_progress`；
- 错误消息统一经 `credential_service.redact_sensitive` 处理，凭证值不进入记录/日志/响应；
- 调度器默认关闭（`SYNC_SCHEDULER_ENABLED=false`），开启后后台线程按 `SYNC_SCHEDULER_POLL_SECONDS`
  轮询到期任务；测试可直接调用 `run_due_tasks` 注入时间验证到期逻辑。
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError
from app.db.models import KnowledgeEntry, KnowledgeSource, SyncRecord, SyncTask, utcnow
from app.db.session import get_session_factory
from app.services import baoyanwang_service, credential_service, feishu_service
from app.services.baoyanwang_service import BaoyanwangError
from app.services.credential_service import active_secret_values, redact_sensitive
from app.services.feishu_service import FeishuError

logger = logging.getLogger("yantu.sync")

# 单飞锁：source_id -> threading.Lock；仅保护“检查并占用”的临界区，执行同步使用独立的 in_progress 集合
_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_in_progress: set[str] = set()


def _acquire_single_flight(source_id: str) -> bool:
    """尝试占用数据源单飞标记；成功返回 True，已有同步进行中返回 False。"""

    with _locks_guard:
        _locks.setdefault(source_id, threading.Lock())
        if source_id in _in_progress:
            return False
        _in_progress.add(source_id)
        return True


def _release_single_flight(source_id: str) -> None:
    """释放数据源单飞标记。"""

    with _locks_guard:
        _in_progress.discard(source_id)


def is_syncing(source_id: str) -> bool:
    """查询数据源当前是否正在同步（供控制台状态展示与测试）。"""

    with _locks_guard:
        return source_id in _in_progress


def _safe_message(message: str | None, secrets: list[str] | None = None) -> str | None:
    """对错误消息做凭证脱敏，防止上游异常或请求信息泄露密码/Cookie/Token。"""

    return redact_sensitive(message, secrets if secrets is not None else active_secret_values())


def serialize_sync_record(record: SyncRecord, *, secrets: list[str] | None = None) -> dict[str, Any]:
    """序列化同步记录（错误消息已脱敏，不含任何凭证）；列表场景可传入一次计算的 secrets 复用。"""

    resolved_secrets = secrets if secrets is not None else active_secret_values()
    return {
        "id": record.id,
        "task_id": record.task_id,
        "source_id": record.source_id,
        "trigger_type": record.trigger_type,
        "operator_admin_id": record.operator_admin_id,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "finished_at": record.finished_at.isoformat() if record.finished_at else None,
        "status": record.status,
        "items_fetched": record.items_fetched,
        "items_created": record.items_created,
        "items_updated": record.items_updated,
        "items_unchanged": record.items_unchanged,
        "items_offline": record.items_offline,
        "items_skipped": record.items_skipped,
        "summary": record.summary,
        "error_code": record.error_code,
        "error_message": redact_sensitive(record.error_message, resolved_secrets),
        "retryable": record.retryable,
        "manual_action_hint": record.manual_action_hint,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


def serialize_source(source: KnowledgeSource, *, secrets: list[str] | None = None) -> dict[str, Any]:
    """序列化数据源（含凭证配置状态，只返回布尔值与环境变量名，绝不返回凭证值）。"""

    resolved_secrets = secrets if secrets is not None else active_secret_values()
    return {
        "id": source.id,
        "name": source.name,
        "source_type": source.source_type,
        "url": source.url,
        "config": source.config or {},
        "credential_env_keys": source.credential_env_keys or [],
        "credential_status": credential_service.credential_status(source.source_type),
        "enabled": source.enabled,
        "display_status": source.display_status,
        "sync_enabled": source.sync_enabled,
        "interval_minutes": source.interval_minutes,
        "last_sync_at": source.last_sync_at.isoformat() if source.last_sync_at else None,
        "last_success_at": source.last_success_at.isoformat() if source.last_success_at else None,
        "last_sync_status": source.last_sync_status,
        "last_error_code": source.last_error_code,
        "last_error_message": redact_sensitive(source.last_error_message, resolved_secrets),
        "last_error_retryable": source.last_error_retryable,
        "applicable_year": source.applicable_year,
        "default_credibility": source.default_credibility,
        "syncing": is_syncing(source.id),
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
    }


def _entry_snapshot(entry: KnowledgeEntry) -> dict[str, Any]:
    """提取条目可比较快照字段，用于判断同步后内容是否发生变化（决定 updated / unchanged）。"""

    return {
        "title": entry.title,
        "summary": entry.summary,
        "content": entry.content,
        "school": entry.school,
        "college": entry.college,
        "teacher": entry.teacher,
        "research_directions": entry.research_directions or [],
        "assessment_result": entry.assessment_result,
        "contact_info": entry.contact_info,
        "notes": entry.notes,
        "reputation": entry.reputation,
        "discovery_channel": entry.discovery_channel,
        "extra_fields": entry.extra_fields or {},
        "missing_fields": entry.missing_fields or [],
        "source_url": entry.source_url,
        "source_name": entry.source_name,
        "applicable_year": entry.applicable_year,
        "source_updated_at": entry.source_updated_at,
        "credibility": entry.credibility,
        "confidence_note": entry.confidence_note,
        "tags": entry.tags or [],
    }


def _item_snapshot(item: dict[str, Any]) -> dict[str, Any]:
    """提取归一利目字典的可比较快照（与 `_entry_snapshot` 字段一一对应）。"""

    return {
        "title": item.get("title") or "",
        "summary": item.get("summary"),
        "content": item.get("content"),
        "school": item.get("school"),
        "college": item.get("college"),
        "teacher": item.get("teacher"),
        "research_directions": item.get("research_directions") or [],
        "assessment_result": item.get("assessment_result"),
        "contact_info": item.get("contact_info"),
        "notes": item.get("notes"),
        "reputation": item.get("reputation"),
        "discovery_channel": item.get("discovery_channel"),
        "extra_fields": item.get("extra_fields") or {},
        "missing_fields": item.get("missing_fields") or [],
        "source_url": item.get("source_url"),
        "source_name": item.get("source_name"),
        "applicable_year": item.get("applicable_year"),
        "source_updated_at": item.get("source_updated_at"),
        "credibility": item.get("credibility") or "pending_verification",
        "confidence_note": item.get("confidence_note"),
        "tags": item.get("tags") or [],
    }


def _apply_item_to_entry(entry: KnowledgeEntry, item: dict[str, Any], source: KnowledgeSource, fetched_at: datetime) -> None:
    """把归一化条目字典写入 KnowledgeEntry 对象（新建或更新共用）。"""

    entry.title = (item.get("title") or "")[:256]
    entry.summary = item.get("summary")
    entry.content = item.get("content")
    entry.school = item.get("school")
    entry.college = item.get("college")
    entry.teacher = item.get("teacher")
    entry.research_directions = item.get("research_directions") or []
    entry.assessment_result = item.get("assessment_result")
    entry.contact_info = item.get("contact_info")
    entry.notes = item.get("notes")
    entry.reputation = item.get("reputation")
    entry.discovery_channel = item.get("discovery_channel")
    entry.extra_fields = item.get("extra_fields") or {}
    entry.missing_fields = item.get("missing_fields") or []
    entry.source_url = item.get("source_url")
    entry.source_name = item.get("source_name") or source.name
    entry.applicable_year = item.get("applicable_year")
    entry.source_updated_at = item.get("source_updated_at")
    entry.fetched_at = fetched_at
    entry.credibility = item.get("credibility") or "pending_verification"
    entry.confidence_note = item.get("confidence_note")
    entry.tags = item.get("tags") or []


def upsert_entries(
    db: Session, source: KnowledgeSource, items: list[dict[str, Any]], fetched_at: datetime
) -> dict[str, int]:
    """在调用方事务内把本次同步条目 upsert 到 `knowledge_entries` 并下架缺失记录。

    返回 `{created, updated, unchanged, offline}`；仅当调用方在外部拉取完全成功后调用；
    若后续提交失败，调用方回滚即可保留上次数据。
    """

    existing_rows = db.scalars(select(KnowledgeEntry).where(KnowledgeEntry.source_id == source.id)).all()
    by_external = {row.external_id: row for row in existing_rows}
    created = updated = unchanged = 0
    seen_ids: set[str] = set()
    for item in items:
        external_id = str(item.get("external_id") or "").strip()
        if not external_id:
            continue
        seen_ids.add(external_id)
        snapshot = _item_snapshot(item)
        row = by_external.get(external_id)
        if row is None:
            row = KnowledgeEntry(
                source_id=source.id,
                external_id=external_id,
                entry_type=item.get("entry_type") or "manual",
                display_status="visible",
            )
            _apply_item_to_entry(row, item, source, fetched_at)
            db.add(row)
            created += 1
        else:
            if _entry_snapshot(row) == snapshot:
                row.fetched_at = fetched_at
                if row.display_status == "offline" and row.deleted_at is None:
                    # 之前被下架但本次重新出现，恢复展示
                    row.display_status = "visible"
                    updated += 1
                else:
                    unchanged += 1
            else:
                _apply_item_to_entry(row, item, source, fetched_at)
                if row.display_status == "offline" and row.deleted_at is None:
                    row.display_status = "visible"
                updated += 1
    offline = 0
    for external_id, row in by_external.items():
        if external_id in seen_ids:
            continue
        if row.deleted_at is None and row.display_status == "visible":
            row.display_status = "offline"
            offline += 1
    db.flush()
    return {"created": created, "updated": updated, "unchanged": unchanged, "offline": offline}


def _fetch_source_items(
    source: KnowledgeSource,
    now: datetime,
    *,
    db: Session,
    settings: Settings,
    feishu: feishu_service.FeishuService | None = None,
    adapter: Any | None = None,
    progress_callback: Callable[[str, str, str | None], None] | None = None,
) -> dict[str, Any]:
    """按数据源类型调度适配器并返回归一化条目集合，异常统一转换为 (code, message, retryable, hint)。"""

    if source.source_type == "manual":
        return {"items": [], "skipped": 0, "warnings": [], "skipped_reason": "手工数据源无需外部同步"}
    if source.source_type == "daoshipingjia":
        from app.services import daoshipingjia_sync_service

        return daoshipingjia_sync_service.refresh_dataset(
            db, source, progress_callback=progress_callback
        )
    if source.source_type in {"feishu_bitable", "feishu_doc"}:
        raise FeishuError(
            "feishu_sync_retired",
            "飞书自动同步已下线，请使用一次性导入程序导入导出文件；历史数据已保留",
            retryable=False,
        )
    if source.source_type == "baoyanwang":
        creds = credential_service.load_baoyanwang_credentials()
        if not ((creds.get("cookie") or "").strip() or (creds.get("username") and creds.get("password"))):
            raise BaoyanwangError("credential_missing")
        own_adapter = adapter is None
        current_adapter = adapter or baoyanwang_service.HttpBaoyanwangAdapter(settings=settings)
        try:
            result = current_adapter.fetch_updates(
                creds, since=source.last_success_at, max_items=max(1, settings.baoyanwang_max_items)
            )
        finally:
            if own_adapter and hasattr(current_adapter, "close"):
                current_adapter.close()
        raw_items = result.get("items") or []
        normalized = [
            baoyanwang_service.normalize_update_item(item, source, now)
            for item in raw_items
            if isinstance(item, dict)
        ]
        return {
            "items": normalized,
            "skipped": int(result.get("skipped") or 0),
            "warnings": list(result.get("warnings") or []),
        }
    raise FeishuError("parse_error", f"不支持的数据源类型：{source.source_type}")


def sync_source(
    db: Session,
    source_id: str,
    *,
    trigger_type: str = "manual",
    operator_admin_id: str | None = None,
    task_id: str | None = None,
    settings: Settings | None = None,
    feishu: feishu_service.FeishuService | None = None,
    adapter: Any | None = None,
    now: datetime | None = None,
    progress_callback: Callable[[str, str, str | None], None] | None = None,
) -> SyncRecord:
    """执行一次数据源同步并返回同步记录。

    参数：`source_id` 数据源 ID；`trigger_type` manual/scheduled/retry；`operator_admin_id` 手动触发管理员；
    `task_id` 定时任务 ID；`feishu`/`adapter` 可注入测试替身；`now` 可注入时间（默认 UTC 当前时间）。
    并发占用同一数据源时抛出 `AppError(409, sync_in_progress)`。
    """

    settings = settings or get_settings()
    started = now or utcnow()
    if not _acquire_single_flight(source_id):
        raise AppError(409, "sync_in_progress", "该数据源正在同步中，请稍后重试")
    try:
        source = db.get(KnowledgeSource, source_id)
        if source is None:
            raise AppError(404, "source_not_found", "数据源不存在")
        if source.source_type in {"feishu_bitable", "feishu_doc"}:
            raise AppError(
                410,
                "feishu_sync_retired",
                "飞书自动同步已下线，请使用一次性导入程序导入导出文件；历史数据已保留",
            )
        if not source.enabled:
            raise AppError(400, "source_disabled", "数据源已停用，请先在控制台启用")

        record = SyncRecord(
            source_id=source.id,
            task_id=task_id,
            trigger_type=trigger_type,
            operator_admin_id=operator_admin_id,
            started_at=started,
            status="running",
            summary="同步进行中",
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        record_id = record.id

        try:
            fetched = _fetch_source_items(
                source,
                started,
                db=db,
                settings=settings,
                feishu=feishu,
                adapter=adapter,
                progress_callback=progress_callback,
            )
            finished = now or utcnow()
            if source.source_type == "manual":
                # 手工数据源不执行外部同步：记录 skipped，不触碰条目
                record = db.get(SyncRecord, record_id)
                record.status = "skipped"
                record.finished_at = finished
                record.summary = "手工数据源无需同步，可在运营控制台直接维护条目"
                source_row = db.get(KnowledgeSource, source_id)
                source_row.last_sync_at = finished
                source_row.last_sync_status = "success"
                source_row.last_error_code = None
                source_row.last_error_message = None
                source_row.last_error_retryable = False
                db.commit()
                return record

            if source.source_type == "daoshipingjia":
                counts = dict(fetched.get("counts") or {})
                dataset = dict(fetched.get("dataset") or {})
                record = db.get(SyncRecord, record_id)
                record.status = "success"
                record.finished_at = finished
                record.items_fetched = int(dataset.get("planned_count") or 0)
                record.items_skipped = int(counts.get("failed") or 0)
                record.items_created = int(counts.get("created") or 0)
                record.items_updated = int(counts.get("updated") or 0)
                record.items_unchanged = int(counts.get("unchanged") or 0)
                record.items_offline = 0
                refresh_mode = str(fetched.get("refresh_mode") or "published_snapshot")
                mode_label = (
                    "已通过运行时凭证联网采集并刷新"
                    if refresh_mode.startswith("online_crawl")
                    else "使用已发布脱敏快照刷新（不依赖账号）"
                )
                summary = (
                    f"同步成功：读取导师评价网发布数据集 {dataset.get('planned_count', 0)} 条"
                    f"（站点评价 {dataset.get('site_review_count', 0)} 条，覆盖 "
                    f"{dataset.get('schools_covered', 0)} 所学校 / {dataset.get('teachers_covered', 0)} 位导师）；"
                    f"新增 {record.items_created} 条、更新 {record.items_updated} 条、"
                    f"未变化/人工保留 {record.items_unchanged} 条、失败 {record.items_skipped} 条；"
                    f"来源缺口 {dataset.get('gaps_count', 0)} 条；{mode_label}"
                )
                notes = [str(item) for item in (fetched.get("warnings") or []) if str(item).strip()]
                if notes:
                    summary = f"{summary}；{'；'.join(notes)}"
                record.summary = summary
                source_row = db.get(KnowledgeSource, source_id)
                source_row.last_sync_at = finished
                source_row.last_success_at = finished
                source_row.last_sync_status = "success"
                source_row.last_error_code = None
                source_row.last_error_message = None
                source_row.last_error_retryable = False
                config = dict(source_row.config or {})
                config["last_refresh_record_id"] = record_id
                config["refresh_mode"] = refresh_mode
                source_row.config = config
                _update_task_after_run(db, task_id, finished, "success", source_row.interval_minutes)
                db.commit()
                return record

            items = list(fetched.get("items") or [])
            counts = upsert_entries(db, source, items, finished)
            record = db.get(SyncRecord, record_id)
            record.status = "success"
            record.finished_at = finished
            record.items_fetched = len(items)
            record.items_skipped = int(fetched.get("skipped") or 0)
            record.items_created = counts["created"]
            record.items_updated = counts["updated"]
            record.items_unchanged = counts["unchanged"]
            record.items_offline = counts["offline"]
            warnings = fetched.get("warnings") or []
            summary = (
                f"同步成功：拉取 {len(items)} 条，新增 {counts['created']} 条、更新 {counts['updated']} 条、"
                f"未变化 {counts['unchanged']} 条、下架 {counts['offline']} 条"
                + (f"，跳过 {record.items_skipped} 条" if record.items_skipped else "")
                + (f"；{'；'.join(warnings)}" if warnings else "")
            )
            record.summary = summary
            source_row = db.get(KnowledgeSource, source_id)
            source_row.last_sync_at = finished
            source_row.last_success_at = finished
            source_row.last_sync_status = "success"
            source_row.last_error_code = None
            source_row.last_error_message = None
            source_row.last_error_retryable = False
            _update_task_after_run(db, task_id, finished, "success", source_row.interval_minutes)
            db.commit()
            return record
        except (FeishuError, BaoyanwangError) as exc:
            db.rollback()
            return _mark_failed(
                db,
                record_id,
                source_id,
                task_id,
                started=started,
                finished=now or utcnow(),
                code=exc.code,
                message=_safe_message(exc.message) or "同步失败",
                retryable=exc.retryable,
                hint=exc.hint,
            )
        except AppError as exc:
            db.rollback()
            return _mark_failed(
                db,
                record_id,
                source_id,
                task_id,
                started=started,
                finished=now or utcnow(),
                code=exc.code,
                message=_safe_message(exc.message) or "同步失败",
                retryable=False,
                hint="请检查数据源配置后重试，已有缓存数据已保留",
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "数据源同步异常: %s: %s",
                type(exc).__name__,
                _safe_message(str(exc)),
            )
            db.rollback()
            return _mark_failed(
                db,
                record_id,
                source_id,
                task_id,
                started=started,
                finished=now or utcnow(),
                code="parse_error",
                message=_safe_message(f"同步过程中发生异常：{type(exc).__name__}") or "同步异常",
                retryable=False,
                hint="请检查数据源配置与网络后重试，或人工核对数据源内容；已有缓存数据已保留",
            )
    finally:
        _release_single_flight(source_id)


def _update_task_after_run(
    db: Session, task_id: str | None, finished: datetime, status: str, interval_minutes: int
) -> None:
    """更新同步任务的最近运行时间、状态与下次到期时间。"""

    if not task_id:
        return
    task = db.get(SyncTask, task_id)
    if task is None:
        return
    task.last_run_at = finished
    task.last_status = status
    interval = max(5, interval_minutes or 360)
    task.next_run_at = finished + timedelta(minutes=interval) if task.trigger_mode == "scheduled" else None


def _mark_failed(
    db: Session,
    record_id: str,
    source_id: str,
    task_id: str | None,
    *,
    started: datetime,
    finished: datetime,
    code: str,
    message: str,
    retryable: bool,
    hint: str,
) -> SyncRecord:
    """写入失败同步记录并更新数据源 last_error_*，不清空/不改写既有条目。"""

    record = db.get(SyncRecord, record_id)
    if record is None:
        record = SyncRecord(id=record_id, source_id=source_id, task_id=task_id, started_at=started, status="failed")
        db.add(record)
    record.status = "failed"
    record.finished_at = finished
    record.error_code = code
    record.error_message = _safe_message(message)
    record.retryable = retryable
    record.manual_action_hint = hint
    record.summary = f"同步失败（{code}）：{_safe_message(message)}；已保留上次成功同步的数据"
    source_row = db.get(KnowledgeSource, source_id)
    if source_row is not None:
        source_row.last_sync_at = finished
        source_row.last_sync_status = "failed"
        source_row.last_error_code = code
        source_row.last_error_message = _safe_message(message)
        source_row.last_error_retryable = retryable
        _update_task_after_run(db, task_id, finished, "failed", source_row.interval_minutes)
    db.commit()
    db.refresh(record)
    return record


def retry_record(
    db: Session,
    record_id: str,
    *,
    operator_admin_id: str | None = None,
    settings: Settings | None = None,
    feishu: feishu_service.FeishuService | None = None,
    adapter: Any | None = None,
) -> SyncRecord:
    """对已有同步记录发起一次重试：生成新记录（trigger_type=retry），原记录保持不变。"""

    old = db.get(SyncRecord, record_id)
    if old is None:
        raise AppError(404, "sync_record_not_found", "同步记录不存在")
    if not old.source_id:
        raise AppError(400, "source_missing", "原同步记录缺少数据源，无法重试")
    source = db.get(KnowledgeSource, old.source_id)
    if source is None:
        raise AppError(404, "source_not_found", "数据源不存在")
    return sync_source(
        db,
        source.id,
        trigger_type="retry",
        operator_admin_id=operator_admin_id,
        task_id=old.task_id,
        settings=settings,
        feishu=feishu,
        adapter=adapter,
    )


def is_task_due(task: SyncTask, now: datetime) -> bool:
    """判断定时任务在 `now` 是否到期：需启用、触发模式为 scheduled，且 next_run_at 为空或已过。"""

    if not task.enabled or task.trigger_mode != "scheduled":
        return False
    if task.next_run_at is None:
        return True
    next_run = task.next_run_at
    if next_run.tzinfo is None:
        next_run = next_run.replace(tzinfo=timezone.utc)
    now_aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return next_run <= now_aware


def run_due_tasks(
    db: Session,
    *,
    now: datetime | None = None,
    settings: Settings | None = None,
    feishu: feishu_service.FeishuService | None = None,
    adapter_factory: Callable[[], Any] | None = None,
) -> list[SyncRecord]:
    """执行全部到期的定时同步任务，返回本次生成的同步记录列表。

    单个任务失败不影响其它任务；已被进程内单飞锁占用的数据源跳过（等待下一轮）。
    """

    settings = settings or get_settings()
    current = now or utcnow()
    tasks = db.scalars(select(SyncTask).where(SyncTask.enabled.is_(True))).all()
    results: list[SyncRecord] = []
    for task in tasks:
        if not is_task_due(task, current):
            continue
        source = db.get(KnowledgeSource, task.source_id)
        if source is not None and source.source_type in {"feishu_bitable", "feishu_doc"}:
            # 飞书自动同步已下线：调度器跳过历史飞书任务，不发起任何外部请求
            continue
        if is_syncing(task.source_id):
            continue
        adapter = adapter_factory() if adapter_factory else None
        try:
            record = sync_source(
                db,
                task.source_id,
                trigger_type="scheduled",
                task_id=task.id,
                settings=settings,
                feishu=feishu,
                adapter=adapter,
                now=current,
            )
            results.append(record)
        except AppError as exc:
            logger.info("跳过到期任务 %s：%s", task.id, exc.message)
        except Exception:  # noqa: BLE001
            logger.error("调度同步任务失败: task=%s", task.id)
    return results


class SyncScheduler:
    """后台定时同步调度器（daemon 线程）：仅在 `SYNC_SCHEDULER_ENABLED=true` 时由应用生命周期启动。"""

    def __init__(self, poll_seconds: int | None = None) -> None:
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._poll_seconds = poll_seconds or get_settings().resolved_sync_poll_seconds

    def start(self) -> None:
        """启动后台轮询线程（幂等）。"""

        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="yantu-sync-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        """通知后台线程退出并等待回收。"""

        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _loop(self) -> None:
        """轮询循环：每轮获取独立数据库会话执行到期任务，异常只记日志不终止调度器。"""

        while not self._stop_event.wait(self._poll_seconds):
            session = None
            try:
                session = get_session_factory()()
                records = run_due_tasks(session)
                if records:
                    logger.info("定时同步执行 %d 个任务", len(records))
            except Exception:  # noqa: BLE001
                logger.error("定时同步调度轮询异常: %s", "调度器已记录并继续轮询")
            finally:
                if session is not None:
                    session.close()

    @property
    def running(self) -> bool:
        """调度线程是否存活。"""

        return self._thread is not None and self._thread.is_alive()


_scheduler: SyncScheduler | None = None


def start_scheduler_if_enabled() -> SyncScheduler | None:
    """当配置 `SYNC_SCHEDULER_ENABLED=true` 时启动全局调度器，否则返回 None。"""

    global _scheduler
    settings = get_settings()
    if not settings.sync_scheduler_enabled:
        return None
    _scheduler = SyncScheduler(settings.resolved_sync_poll_seconds)
    _scheduler.start()
    logger.info("后台定时同步调度器已启动（轮询间隔 %d 秒）", settings.resolved_sync_poll_seconds)
    return _scheduler


def reload_scheduler_from_settings() -> SyncScheduler | None:
    """运行配置写入后按最新 `SYNC_SCHEDULER_*` 重载调度器（关闭时停止，启用时重启）。"""

    global _scheduler
    stop_scheduler()
    return start_scheduler_if_enabled()


def stop_scheduler() -> None:
    """停止全局调度器（应用关闭或测试收尾调用）。"""

    global _scheduler
    if _scheduler is not None:
        _scheduler.stop()
        _scheduler = None
