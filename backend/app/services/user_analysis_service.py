"""运营控制台「用户分析」只读统计服务。

口径要点（与 `monitor_service.py` 既有监控口径独立，不修改既有监控接口）：
- 有效活跃事件四来源：消息、服务调用、有效进度更新（非未开始或含摘要）、有效档案更新
  （`created_at IS NULL` 或 `updated_at > created_at`，排除注册时初始档案与初始化进度）；
- 窗口内去重活跃人数与按 UTC 自然日分别去重活跃人数严格区分，不混用；
- 学院归属按查询时最新学籍四字段确定；未补齐账号统一归入「未补齐学籍」分组；
- 全部只读查询，不访问外部网络，不返回密码哈希、令牌或聊天正文。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Message, ProgressItem, ServiceRun, StudentProfile, User
from app.services import student_profile_service

PERIOD_DAYS: dict[str, int] = {"day": 1, "week": 7, "month": 30}
MAX_RANGE_DAYS = 90
UNKNOWN_COLLEGE_DISPLAY = "未补齐学籍"

DEFINITIONS: dict[str, str] = {
    "active_user": "统计窗口内产生消息、服务调用、有效进度更新或有效档案更新的去重学生数（窗口内去重）",
    "active_behavior": "统计窗口内消息数 + 服务调用数 + 有效进度更新项数 + 有效档案更新数之和",
    "daily_active_user": "每个 UTC 自然日内去重活跃学生数；跨天重复计，不等于窗口内去重活跃人数",
    "average_daily_active": "窗口内每日去重活跃人数之和 ÷ 窗口自然日数（含零活跃日）",
    "active_rate": "学院活跃人数 ÷ 学院学生人数；分母为 0 时不计算",
    "unknown_college": "缺少学号/学院/专业/姓名任一字段的账号统一归入「未补齐学籍」，不计入具体学院",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value: datetime | None) -> datetime | None:
    """将数据库时间按 UTC 解释（SQLite 可能返回无时区时间）。"""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    normalized = _to_utc(value)
    return normalized.isoformat() if normalized else None


def _parse_date(value: str | None, field_label: str) -> date | None:
    """解析 YYYY-MM-DD 日期字符串，非法时返回中文 422 错误。"""

    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise AppError(422, "validation_error", f"{field_label}格式需为 YYYY-MM-DD") from exc
    if parsed.isoformat() != raw:
        raise AppError(422, "validation_error", f"{field_label}格式需为 YYYY-MM-DD")
    return parsed


def resolve_range(
    *,
    period: str | None,
    start_date: str | None,
    end_date: str | None,
    now: datetime,
) -> tuple[str, date, date, int]:
    """解析周期预设或自定义日期区间，返回 (period_key, start, end, days)。"""

    start_raw = (start_date or "").strip()
    end_raw = (end_date or "").strip()
    if bool(start_raw) != bool(end_raw):
        raise AppError(422, "validation_error", "开始日期与结束日期需同时提供")
    if start_raw and end_raw:
        start = _parse_date(start_raw, "开始日期")
        end = _parse_date(end_raw, "结束日期")
        assert start is not None and end is not None
        if start > end:
            raise AppError(422, "validation_error", "开始日期不能晚于结束日期")
        days = (end - start).days + 1
        if days > MAX_RANGE_DAYS:
            raise AppError(422, "validation_error", f"统计周期跨度不能超过 {MAX_RANGE_DAYS} 天")
        return "custom", start, end, days

    period_key = (period or "week").strip().lower()
    if period_key not in PERIOD_DAYS:
        raise AppError(422, "validation_error", "周期仅支持 day、week、month")
    days = PERIOD_DAYS[period_key]
    today = _to_utc(now).date() if now else _utcnow().date()
    end = today
    start = today - timedelta(days=days - 1)
    return period_key, start, end, days


def _round_or_none(value: float | None, digits: int) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def build_user_analysis(
    db: Session,
    *,
    period: str | None = "week",
    start_date: str | None = None,
    end_date: str | None = None,
    college: str | None = None,
    sort: str = "desc",
    limit: int = 10,
    include_unknown: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """构造用户分析快照：周期概览、按天活跃趋势、活跃学生排行与学院维度表格。"""

    current = _to_utc(now) or _utcnow()
    period_key, range_start, range_end, days = resolve_range(
        period=period, start_date=start_date, end_date=end_date, now=current
    )
    sort_key = (sort or "desc").strip().lower()
    if sort_key not in ("desc", "asc"):
        raise AppError(422, "validation_error", "排序方向仅支持 desc 或 asc")
    if not isinstance(limit, int) or limit < 1 or limit > 50:
        raise AppError(422, "validation_error", "limit 需为 1-50 的整数")

    college_filter = student_profile_service.clean_text(college)
    if college_filter is not None and len(college_filter) > 128:
        raise AppError(422, "validation_error", "学院筛选长度不能超过 128 个字符")

    # 边界统一 UTC 自然日：[start 00:00, end+1 00:00)，数据库内按无时区 UTC 比较
    start_dt = datetime.combine(range_start, time.min)
    end_exclusive_dt = datetime.combine(range_end + timedelta(days=1), time.min)

    # 读取全部学生账号与档案（含未补齐），用于口径分母、学院归属与排行信息
    users = list(db.execute(select(User.id, User.username)).all())
    profiles = {profile.user_id: profile for profile in db.scalars(select(StudentProfile)).all()}
    student_infos: dict[str, dict[str, Any]] = {}
    for user_id, username in users:
        uid = str(user_id)
        profile = profiles.get(uid)
        requires, missing, values = student_profile_service.required_fields_status(profile)
        student_infos[uid] = {
            "username": str(username),
            "complete": not requires,
            "missing": missing,
            "values": values,
            "college": values["college"] if not requires else None,
        }

    available_colleges = sorted(
        {info["college"] for info in student_infos.values() if info["complete"] and info["college"]}
    )

    if college_filter:
        scope_ids = {
            uid
            for uid, info in student_infos.items()
            if info["complete"] and info["college"] == college_filter
        }
        completed_total = len(scope_ids)
        incomplete_total = 0
    else:
        scope_ids = set(student_infos.keys())
        completed_total = sum(1 for info in student_infos.values() if info["complete"])
        incomplete_total = len(student_infos) - completed_total
    students_total = len(scope_ids)

    # 聚合窗口内四类有效活跃事件
    user_behaviors: dict[str, int] = defaultdict(int)
    user_days: dict[str, set[str]] = defaultdict(set)
    user_last: dict[str, datetime] = {}
    day_active_users: dict[str, set[str]] = defaultdict(set)
    day_behaviors: dict[str, int] = defaultdict(int)

    def record_event(user_id: Any, occurred_at: datetime | None) -> None:
        if user_id is None:
            return
        uid = str(user_id)
        if uid not in scope_ids:
            return
        occurred = _to_utc(occurred_at)
        if occurred is None:
            return
        day_key = occurred.date().isoformat()
        user_behaviors[uid] += 1
        user_days[uid].add(day_key)
        existing_last = user_last.get(uid)
        if existing_last is None or occurred > existing_last:
            user_last[uid] = occurred
        day_active_users[day_key].add(uid)
        day_behaviors[day_key] += 1

    for user_id, created_at in db.execute(
        select(Message.user_id, Message.created_at).where(
            Message.created_at >= start_dt, Message.created_at < end_exclusive_dt
        )
    ).all():
        record_event(user_id, created_at)

    for user_id, created_at in db.execute(
        select(ServiceRun.user_id, ServiceRun.created_at).where(
            ServiceRun.created_at >= start_dt, ServiceRun.created_at < end_exclusive_dt
        )
    ).all():
        record_event(user_id, created_at)

    for user_id, updated_at in db.execute(
        select(ProgressItem.user_id, ProgressItem.updated_at).where(
            ProgressItem.updated_at >= start_dt,
            ProgressItem.updated_at < end_exclusive_dt,
            or_(
                ProgressItem.status != "not_started",
                func.coalesce(ProgressItem.summary, "") != "",
            ),
        )
    ).all():
        record_event(user_id, updated_at)

    for user_id, updated_at in db.execute(
        select(StudentProfile.user_id, StudentProfile.updated_at).where(
            StudentProfile.updated_at >= start_dt,
            StudentProfile.updated_at < end_exclusive_dt,
            or_(
                StudentProfile.created_at.is_(None),
                StudentProfile.updated_at > StudentProfile.created_at,
            ),
        )
    ).all():
        record_event(user_id, updated_at)

    active_ids = set(user_behaviors.keys())
    active_users_total = len(active_ids)
    active_behaviors_total = sum(user_behaviors.values())

    daily_active_series = [
        len(day_active_users.get((range_start + timedelta(days=offset)).isoformat(), set()))
        for offset in range(days)
    ]
    avg_daily_active = round(sum(daily_active_series) / days, 1) if days > 0 else None
    behaviors_per_student = (
        round(active_behaviors_total / students_total, 2) if students_total > 0 else None
    )

    # 趋势：每日补零，附带当日活跃学生所属学院前 5（未补齐归为「未补齐学籍」）
    trend_items: list[dict[str, Any]] = []
    for offset in range(days):
        day = range_start + timedelta(days=offset)
        day_key = day.isoformat()
        active_today = day_active_users.get(day_key, set())
        college_counter: Counter[str] = Counter()
        for uid in active_today:
            info = student_infos[uid]
            college_counter[info["college"] if info["complete"] else UNKNOWN_COLLEGE_DISPLAY] += 1
        active_colleges = [
            {"college": name, "active_users": count}
            for name, count in sorted(college_counter.items(), key=lambda item: (-item[1], item[0]))[:5]
        ]
        trend_items.append(
            {
                "date": day_key,
                "active_users": len(active_today),
                "active_behaviors": int(day_behaviors.get(day_key, 0)),
                "active_colleges": active_colleges,
            }
        )

    # 活跃学生排行：主键活跃行为数升/降，次序固定 active_days DESC、last_active_at DESC、user_id ASC
    def ranking_key(uid: str) -> tuple:
        behaviors = user_behaviors[uid]
        primary = -behaviors if sort_key == "desc" else behaviors
        last = user_last[uid].timestamp()
        return (primary, -len(user_days[uid]), -last, uid)

    ranked_ids = sorted((uid for uid in active_ids if user_behaviors[uid] > 0), key=ranking_key)[:limit]
    ranking_items: list[dict[str, Any]] = []
    for index, uid in enumerate(ranked_ids, start=1):
        info = student_infos[uid]
        values = info["values"]
        ranking_items.append(
            {
                "rank": index,
                "user_id": uid,
                "username": info["username"],
                "full_name": values["full_name"],
                "student_no": values["student_no"],
                "college": values["college"],
                "major": values["major"],
                "active_behaviors": int(user_behaviors[uid]),
                "active_days": len(user_days[uid]),
                "last_active_at": _iso(user_last[uid]),
            }
        )

    # 学院维度表格：四字段补齐按当前学院分组；未补齐账号单列并固定末尾
    college_groups: dict[str, list[str]] = defaultdict(list)
    incomplete_ids: list[str] = []
    for uid in scope_ids:
        info = student_infos[uid]
        if info["complete"] and info["college"]:
            college_groups[info["college"]].append(uid)
        else:
            incomplete_ids.append(uid)

    def build_college_row(
        college_name: str | None,
        display_name: str,
        is_unknown: bool,
        member_ids: list[str],
    ) -> dict[str, Any]:
        student_count = len(member_ids)
        active_members = [uid for uid in member_ids if uid in active_ids]
        active_count = len(active_members)
        behaviors_count = sum(user_behaviors.get(uid, 0) for uid in member_ids)
        return {
            "college": college_name,
            "display_name": display_name,
            "is_unknown": is_unknown,
            "student_count": student_count,
            "active_users": active_count,
            "active_rate": _round_or_none(active_count / student_count, 4) if student_count > 0 else None,
            "active_behaviors": int(behaviors_count),
            "avg_behaviors": _round_or_none(behaviors_count / student_count, 2) if student_count > 0 else None,
        }

    college_rows = [
        build_college_row(college_name, college_name, False, member_ids)
        for college_name, member_ids in college_groups.items()
    ]
    college_rows.sort(
        key=lambda row: (
            -row["active_users"],
            -row["active_behaviors"],
            -row["student_count"],
            str(row["display_name"]),
        )
    )
    if not college_filter and include_unknown and incomplete_total > 0:
        unknown_row = build_college_row(None, UNKNOWN_COLLEGE_DISPLAY, True, incomplete_ids)
        college_rows.append(unknown_row)

    return {
        "generated_at": current.isoformat(),
        "range": {
            "period": period_key,
            "start_date": range_start.isoformat(),
            "end_date": range_end.isoformat(),
            "days": days,
            "timezone": "UTC",
        },
        "filters": {
            "college": college_filter,
            "available_colleges": available_colleges,
        },
        "definitions": dict(DEFINITIONS),
        "period": {
            "active_users": active_users_total,
            "active_behaviors": int(active_behaviors_total),
            "behaviors_per_student": behaviors_per_student,
            "avg_daily_active_users": avg_daily_active,
            "students_total": students_total,
            "completed_students": completed_total,
            "incomplete_students": incomplete_total,
        },
        "trend": {
            "unit": "day",
            "days": days,
            "average_daily_active_users": avg_daily_active,
            "items": trend_items,
        },
        "ranking": {
            "sort": sort_key,
            "limit": limit,
            "items": ranking_items,
        },
        "colleges": {
            "total": len(college_rows),
            "items": college_rows,
        },
    }
