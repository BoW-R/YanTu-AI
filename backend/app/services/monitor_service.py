"""运营监控统计服务：基于既有业务表计算用户数量、使用情况、内容与运营指标。

约束：
- 全部只读查询，不触发任何外部网络请求；
- 用户明细只返回安全字段，绝不返回 `password_hash`、档案正文、聊天内容或令牌；
- 时间窗口统一按 UTC 自然日计算，SQLite 中存储的无时区时间统一按 UTC 解释。
"""
from __future__ import annotations

import copy
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, exists, func, or_, select, union
from sqlalchemy.orm import Session

from app.db.models import (
    AdminUser,
    AuditLog,
    Conversation,
    CuratedLink,
    KnowledgeEntry,
    KnowledgeSource,
    Message,
    ProgressItem,
    PublishRecord,
    ServiceRun,
    StudentProfile,
    StudentVoteHash,
    SyncRecord,
    SyncTask,
    User,
)
from app.core.perf_settings import get_perf_settings
from app.db.session import get_current_database_url, get_data_revision
from app.services import runtime_config_service, student_profile_service
from app.services.perf_cache import MISS, BoundedLRUCache, SingleFlight, cache_enabled
from app.services.runtime_config_service import get_config_revision, get_effective_settings

_ACTIVITY_TABLES = (
    (Message, "created_at"),
    (ServiceRun, "created_at"),
    (StudentProfile, "updated_at"),
    (ProgressItem, "updated_at"),
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    normalized = _to_utc(value)
    return normalized.isoformat() if normalized else None


def _db_naive(value: datetime) -> datetime:
    normalized = _to_utc(value) or _utcnow()
    return normalized.replace(tzinfo=None)


def _window_start(now: datetime, days: int) -> datetime:
    return _db_naive(now - timedelta(days=days))


def _today_start(now: datetime) -> datetime:
    return _db_naive(datetime(now.year, now.month, now.day, tzinfo=timezone.utc))


def _active_users_count(db: Session, start: datetime) -> int:
    subqueries = []
    for model, column_name in _ACTIVITY_TABLES:
        column = getattr(model, column_name)
        subqueries.append(select(model.user_id.label("user_id")).where(column >= start))
    merged = union(*subqueries).subquery()
    return int(db.scalar(select(func.count(func.distinct(merged.c.user_id)))) or 0)


_SUMMARY_CACHE = BoundedLRUCache(max_entries=32, max_bytes=4 * 1024 * 1024)
_TRENDS_CACHE = BoundedLRUCache(max_entries=32, max_bytes=4 * 1024 * 1024)
_SUMMARY_SINGLEFLIGHT = SingleFlight()
_TRENDS_SINGLEFLIGHT = SingleFlight()


def build_summary(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """构造监控概览：用户指标、使用/内容/运营统计与配置状态（不含任何密钥值）。

    `now` 为空时按 `(数据库地址, 数据版本, 配置版本)` 缓存整体结果（TTL 可配置、单飞刷新），
    写操作提交/刷新后版本号变化立即失效；显式传入 `now` 时不走缓存，保持窗口计算可控。
    """

    if now is None and cache_enabled():
        ttl = float(get_perf_settings().monitor_summary_cache_seconds or 0.0)
        if ttl > 0:
            cache_key = ("monitor_summary", get_current_database_url(), get_data_revision(), get_config_revision())
            cached = _SUMMARY_CACHE.get(cache_key)
            if cached is not MISS:
                return copy.deepcopy(cached)

            def _build_cached() -> dict[str, Any]:
                result = _build_summary_uncached(db, now=None)
                _SUMMARY_CACHE.set(cache_key, result, size=4096, ttl=ttl)
                return result

            result = _SUMMARY_SINGLEFLIGHT.run(("monitor_summary", cache_key), _build_cached)
            return copy.deepcopy(result)
    return _build_summary_uncached(db, now=now)


def _build_summary_uncached(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    current = _to_utc(now) or _utcnow()
    today_start = _today_start(current)
    start_7d = _window_start(current, 7)
    start_30d = _window_start(current, 30)

    # 单次聚合用户指标：条件计数 + 基于索引的 EXISTS 活跃/关联判定（等价于原多项独立 DISTINCT 查询）
    active_7d_expr = or_(
        exists(select(1).where(Message.user_id == User.id, Message.created_at >= start_7d)),
        exists(select(1).where(ServiceRun.user_id == User.id, ServiceRun.created_at >= start_7d)),
        exists(select(1).where(StudentProfile.user_id == User.id, StudentProfile.updated_at >= start_7d)),
        exists(select(1).where(ProgressItem.user_id == User.id, ProgressItem.updated_at >= start_7d)),
    )
    active_30d_expr = or_(
        exists(select(1).where(Message.user_id == User.id, Message.created_at >= start_30d)),
        exists(select(1).where(ServiceRun.user_id == User.id, ServiceRun.created_at >= start_30d)),
        exists(select(1).where(StudentProfile.user_id == User.id, StudentProfile.updated_at >= start_30d)),
        exists(select(1).where(ProgressItem.user_id == User.id, ProgressItem.updated_at >= start_30d)),
    )
    user_row = db.execute(
        select(
            func.count(),
            func.coalesce(func.sum(case((User.created_at >= today_start, 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.created_at >= start_7d, 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.created_at >= start_30d, 1), else_=0)), 0),
            func.coalesce(func.sum(case((exists(select(1).where(StudentProfile.user_id == User.id)), 1), else_=0)), 0),
            func.coalesce(func.sum(case((exists(select(1).where(Conversation.user_id == User.id)), 1), else_=0)), 0),
            func.coalesce(func.sum(case((exists(select(1).where(ServiceRun.user_id == User.id)), 1), else_=0)), 0),
            func.coalesce(func.sum(case((active_7d_expr, 1), else_=0)), 0),
            func.coalesce(func.sum(case((active_30d_expr, 1), else_=0)), 0),
        ).select_from(User)
    ).one()
    users = {
        "total": int(user_row[0] or 0),
        "new_today": int(user_row[1] or 0),
        "new_7d": int(user_row[2] or 0),
        "new_30d": int(user_row[3] or 0),
        "with_profile": int(user_row[4] or 0),
        "with_conversation": int(user_row[5] or 0),
        "with_service_run": int(user_row[6] or 0),
        "active_7d": int(user_row[7] or 0),
        "active_30d": int(user_row[8] or 0),
    }

    usage_row = db.execute(
        select(
            select(func.count()).select_from(Conversation).scalar_subquery(),
            select(func.count()).select_from(Message).scalar_subquery(),
            select(func.count()).select_from(ServiceRun).scalar_subquery(),
        )
    ).one()
    service_rows = db.execute(
        select(ServiceRun.service, func.count()).group_by(ServiceRun.service).order_by(ServiceRun.service.asc())
    ).all()
    usage = {
        "conversations_total": int(usage_row[0] or 0),
        "messages_total": int(usage_row[1] or 0),
        "service_runs_total": int(usage_row[2] or 0),
        "service_runs_by_service": {str(service or "unknown"): int(count) for service, count in service_rows},
    }

    content_row = db.execute(
        select(
            select(func.count()).select_from(KnowledgeEntry).scalar_subquery(),
            select(func.count())
            .select_from(KnowledgeEntry)
            .where(KnowledgeEntry.display_status == "visible")
            .scalar_subquery(),
            select(func.count()).select_from(CuratedLink).scalar_subquery(),
            select(func.count())
            .select_from(CuratedLink)
            .where(CuratedLink.display_status == "visible")
            .scalar_subquery(),
            select(func.count()).select_from(KnowledgeSource).scalar_subquery(),
            select(func.count())
            .select_from(KnowledgeSource)
            .where(KnowledgeSource.enabled.is_(True))
            .scalar_subquery(),
            select(func.count())
            .select_from(KnowledgeSource)
            .where(KnowledgeSource.last_sync_status == "failed")
            .scalar_subquery(),
        )
    ).one()
    content = {
        "entries_total": int(content_row[0] or 0),
        "entries_visible": int(content_row[1] or 0),
        "curated_links_total": int(content_row[2] or 0),
        "curated_links_visible": int(content_row[3] or 0),
        "sources_total": int(content_row[4] or 0),
        "sources_enabled": int(content_row[5] or 0),
        "sources_failed": int(content_row[6] or 0),
    }

    ops_row = db.execute(
        select(
            select(func.count()).select_from(SyncTask).scalar_subquery(),
            select(func.count()).select_from(SyncTask).where(SyncTask.enabled.is_(True)).scalar_subquery(),
            select(func.count()).select_from(SyncRecord).scalar_subquery(),
            select(func.count()).select_from(SyncRecord).where(SyncRecord.status == "failed").scalar_subquery(),
            select(func.count())
            .select_from(SyncRecord)
            .where(SyncRecord.started_at >= start_7d)
            .scalar_subquery(),
            select(func.count()).select_from(PublishRecord).scalar_subquery(),
            select(func.count())
            .select_from(PublishRecord)
            .where(PublishRecord.status == "manual_pending")
            .scalar_subquery(),
            select(func.count())
            .select_from(PublishRecord)
            .where(PublishRecord.status == "recorded_manual")
            .scalar_subquery(),
            select(func.count()).select_from(AuditLog).scalar_subquery(),
            select(func.count()).select_from(AdminUser).scalar_subquery(),
            select(func.count()).select_from(AdminUser).where(AdminUser.is_active.is_(True)).scalar_subquery(),
        )
    ).one()
    operations = {
        "sync_tasks_total": int(ops_row[0] or 0),
        "sync_tasks_enabled": int(ops_row[1] or 0),
        "sync_records_total": int(ops_row[2] or 0),
        "sync_records_failed": int(ops_row[3] or 0),
        "sync_records_last_7d": int(ops_row[4] or 0),
        "publish_records_total": int(ops_row[5] or 0),
        "publish_records_pending_manual": int(ops_row[6] or 0),
        "publish_records_recorded_manual": int(ops_row[7] or 0),
        "audit_logs_total": int(ops_row[8] or 0),
        "admin_users_total": int(ops_row[9] or 0),
        "admin_users_active": int(ops_row[10] or 0),
    }

    settings = get_effective_settings()
    config_flags = {
        "llm_configured": bool(settings.llm_configured),
        "vote_explore_enabled": bool(settings.vote_explore_enabled),
        "runtime_config_secret_configured_count": runtime_config_service.secret_configured_count(),
    }

    return {
        "generated_at": current.isoformat(),
        "window": {
            "today_start_utc": _to_utc(today_start).isoformat(),
            "now_utc": current.isoformat(),
        },
        "users": users,
        "usage": usage,
        "content": content,
        "operations": operations,
        "config_flags": config_flags,
        "definitions": {
            "active_user": "近窗口内产生消息、服务调用、档案更新或进度更新的去重用户",
            "today": "UTC 自然日",
        },
    }


def _like_pattern(keyword: str) -> str:
    """把检索关键词转为安全的 ILIKE 子串模式（先转义反斜杠，再转义 % 与 _）。"""

    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def list_users(db: Session, *, page: int = 1, page_size: int = 20, q: str | None = None) -> dict[str, Any]:
    """分页列出用户安全字段、学籍四字段与使用统计（无 N+1，不返回密码哈希等敏感信息）。"""

    stmt = select(User).outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    count_stmt = (
        select(func.count(func.distinct(User.id)))
        .select_from(User)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    keyword = (q or "").strip()
    if keyword:
        pattern = _like_pattern(keyword)
        condition = or_(
            User.username.ilike(pattern, escape="\\"),
            StudentProfile.student_no.ilike(pattern, escape="\\"),
            StudentProfile.full_name.ilike(pattern, escape="\\"),
        )
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(User.created_at.desc(), User.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    if not rows:
        return {"items": [], "total": total, "page": page, "page_size": page_size}
    ids = [row.id for row in rows]
    profiles = {
        profile.user_id: profile
        for profile in db.scalars(select(StudentProfile).where(StudentProfile.user_id.in_(ids))).all()
    }

    def grouped(model, column):
        return {
            str(user_id): int(count)
            for user_id, count in db.execute(
                select(model.user_id, func.count()).where(model.user_id.in_(ids)).group_by(model.user_id)
            ).all()
        }

    conv_counts = grouped(Conversation, Conversation.user_id)
    msg_counts = grouped(Message, Message.user_id)
    run_counts = grouped(ServiceRun, ServiceRun.user_id)
    vote_hash_rows = {
        row.user_id: row
        for row in db.scalars(select(StudentVoteHash).where(StudentVoteHash.user_id.in_(ids))).all()
    }

    last_active: dict[str, datetime] = {}

    def collect(model, column):
        for user_id, latest in db.execute(
            select(model.user_id, func.max(column)).where(model.user_id.in_(ids)).group_by(model.user_id)
        ).all():
            normalized = _to_utc(latest)
            if normalized is None:
                continue
            existing = last_active.get(str(user_id))
            if existing is None or normalized > existing:
                last_active[str(user_id)] = normalized

    collect(Message, Message.created_at)
    collect(ServiceRun, ServiceRun.created_at)
    collect(StudentProfile, StudentProfile.updated_at)
    collect(ProgressItem, ProgressItem.updated_at)

    from app.services import vote_hash_service

    items = []
    for row in rows:
        profile = profiles.get(row.id)
        fields = student_profile_service.profile_field_values(profile)
        hash_row = vote_hash_rows.get(row.id)
        hash_masked = vote_hash_service.masked_hash_from_record(hash_row) if hash_row is not None else None
        items.append(
            {
                "id": row.id,
                "username": row.username,
                "student_no": fields["student_no"],
                "full_name": fields["full_name"],
                "college": fields["college"],
                "major": fields["major"],
                "created_at": _iso(row.created_at),
                "has_profile": profile is not None,
                "conversation_count": conv_counts.get(row.id, 0),
                "message_count": msg_counts.get(row.id, 0),
                "service_run_count": run_counts.get(row.id, 0),
                "last_active_at": last_active[row.id].isoformat() if row.id in last_active else None,
                "vote_hash_status": "saved" if hash_row is not None else "none",
                "vote_hash_saved_at": _iso(hash_row.saved_at) if hash_row is not None else None,
                "vote_hash_masked": hash_masked,
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def list_vote_accounts(db: Session, *, page: int = 1, page_size: int = 20, q: str | None = None) -> dict[str, Any]:
    """分页列出已注册/登录保研定位站点的客户端学生账号与 Hash 状态（仅管理员，不返回 Hash 明文）。"""

    from app.services import vote_hash_service

    stmt = (
        select(User, StudentVoteHash, StudentProfile)
        .join(StudentVoteHash, StudentVoteHash.user_id == User.id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    count_stmt = (
        select(func.count(StudentVoteHash.user_id))
        .select_from(StudentVoteHash)
        .join(User, User.id == StudentVoteHash.user_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    keyword = (q or "").strip()
    if keyword:
        pattern = _like_pattern(keyword)
        condition = or_(
            User.username.ilike(pattern, escape="\\"),
            StudentProfile.student_no.ilike(pattern, escape="\\"),
            StudentProfile.full_name.ilike(pattern, escape="\\"),
        )
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    total = int(db.scalar(count_stmt) or 0)
    rows = list(db.execute(stmt.order_by(StudentVoteHash.saved_at.desc()).offset((page - 1) * page_size).limit(page_size)).all())
    items = []
    for user, hash_row, profile in rows:
        fields = student_profile_service.profile_field_values(profile)
        masked = vote_hash_service.masked_hash_from_record(hash_row)
        items.append(
            {
                "user_id": user.id,
                "username": user.username,
                "student_no": fields["student_no"],
                "full_name": fields["full_name"],
                "college": fields["college"],
                "major": fields["major"],
                "vote_hash_status": "saved" if masked else "missing",
                "vote_hash_saved_at": _iso(hash_row.saved_at),
                "vote_hash_masked": masked,
                "vote_hash_source": hash_row.hash_source,
                "vote_hash_source_label": vote_hash_service.SOURCE_LABELS.get(hash_row.hash_source, hash_row.hash_source),
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def build_trends(db: Session, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    """构造逐日趋势（UTC），支持 7/30 天并补零；`now` 为空时按版本缓存（TTL 可配置、单飞刷新）。"""

    if now is None and cache_enabled():
        ttl = float(get_perf_settings().monitor_summary_cache_seconds or 0.0)
        if ttl > 0:
            cache_key = (
                "monitor_trends",
                days,
                get_current_database_url(),
                get_data_revision(),
                get_config_revision(),
            )
            cached = _TRENDS_CACHE.get(cache_key)
            if cached is not MISS:
                return copy.deepcopy(cached)

            def _build_cached() -> dict[str, Any]:
                result = _build_trends_uncached(db, days=days, now=None)
                _TRENDS_CACHE.set(cache_key, result, size=4096, ttl=ttl)
                return result

            result = _TRENDS_SINGLEFLIGHT.run(("monitor_trends", cache_key), _build_cached)
            return copy.deepcopy(result)
    return _build_trends_uncached(db, days=days, now=now)


def _build_trends_uncached(db: Session, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    current = _to_utc(now) or _utcnow()
    today: date = current.date()
    start_date = today - timedelta(days=days - 1)
    start_dt = _db_naive(datetime(start_date.year, start_date.month, start_date.day, tzinfo=timezone.utc))

    new_users: dict[str, int] = defaultdict(int)
    for day, count in db.execute(
        select(func.date(User.created_at), func.count())
        .where(User.created_at >= start_dt)
        .group_by(func.date(User.created_at))
    ).all():
        new_users[str(day)] = int(count)

    message_counts: dict[str, int] = defaultdict(int)
    for day, count in db.execute(
        select(func.date(Message.created_at), func.count())
        .where(Message.created_at >= start_dt)
        .group_by(func.date(Message.created_at))
    ).all():
        message_counts[str(day)] = int(count)

    service_counts: dict[str, int] = defaultdict(int)
    for day, count in db.execute(
        select(func.date(ServiceRun.created_at), func.count())
        .where(ServiceRun.created_at >= start_dt)
        .group_by(func.date(ServiceRun.created_at))
    ).all():
        service_counts[str(day)] = int(count)

    active_sets: dict[str, set[str]] = defaultdict(set)
    activity_queries = []
    for model, column_name in _ACTIVITY_TABLES:
        column = getattr(model, column_name)
        activity_queries.append(
            select(func.date(column).label("day"), model.user_id.label("user_id")).where(column >= start_dt)
        )
    merged = union(*activity_queries).subquery()
    for day, user_id in db.execute(select(merged.c.day, merged.c.user_id)).all():
        if day is not None and user_id:
            active_sets[str(day)].add(str(user_id))

    items = []
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        key = day.isoformat()
        items.append(
            {
                "date": key,
                "new_users": new_users.get(key, 0),
                "active_users": len(active_sets.get(key, set())),
                "messages": message_counts.get(key, 0),
                "service_runs": service_counts.get(key, 0),
            }
        )
    return {"days": days, "items": items}
