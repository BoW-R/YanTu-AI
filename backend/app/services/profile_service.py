"""学生档案服务：字段级合并、完整度计算与进度联动。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import StudentProfile
from app.services import progress_service, student_profile_service
from app.services.common import profile_to_dict

LIST_FIELDS = {
    "research_experiences",
    "publications",
    "competitions",
    "projects_internships",
    "interests",
    "target_schools",
    "target_regions",
}
SCALAR_FIELDS = [
    "undergrad_school", "college", "major", "grade", "enrollment_year", "gpa", "gpa_scale",
    "rank_percent", "rank_text", "cet4", "cet6", "extra_notes",
]

# 12 个画像字段：用于完整度与缺失项提示
PROFILE_COMPONENTS: list[tuple[str, str]] = [
    ("undergrad_school", "本科院校"),
    ("college", "所属学院"),
    ("major", "本科专业"),
    ("grade", "当前年级"),
    ("academic_score", "GPA 及专业排名"),
    ("english", "英语四六级成绩"),
    ("research_experiences", "科研经历"),
    ("publications", "论文发表情况"),
    ("competitions", "学科竞赛及获奖"),
    ("projects_internships", "项目/实习经历"),
    ("interests", "感兴趣研究方向"),
    ("target_preferences", "目标院校及地域偏好"),
]


def _has_value(value: Any) -> bool:
    """判断字段是否有有效值：None/空串/空集合视为未填写，数值 0 视为已填写。"""

    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True


def completeness_from_dict(data: dict[str, Any] | None) -> tuple[float, list[str]]:
    """基于已转换的档案字典计算 12 项画像字段完整度（0-1）与缺失中文标签列表。"""

    if data is None:
        return 0.0, [label for _key, label in PROFILE_COMPONENTS]
    checks: dict[str, bool] = {
        "undergrad_school": _has_value(data.get("undergrad_school")),
        "college": _has_value(data.get("college")),
        "major": _has_value(data.get("major")),
        "grade": _has_value(data.get("grade")),
        "academic_score": _has_value(data.get("gpa")) or _has_value(data.get("rank_percent")) or _has_value(data.get("rank_text")),
        "english": _has_value(data.get("cet4")) or _has_value(data.get("cet6")),
        "research_experiences": _has_value(data.get("research_experiences")),
        "publications": _has_value(data.get("publications")),
        "competitions": _has_value(data.get("competitions")),
        "projects_internships": _has_value(data.get("projects_internships")),
        "interests": _has_value(data.get("interests")),
        "target_preferences": _has_value(data.get("target_schools")) or _has_value(data.get("target_regions")),
    }
    missing = [label for key, label in PROFILE_COMPONENTS if not checks[key]]
    filled = len(PROFILE_COMPONENTS) - len(missing)
    return round(filled / len(PROFILE_COMPONENTS), 4), missing


def completeness_info(profile: StudentProfile | None) -> tuple[float, list[str]]:
    """计算 12 项画像字段完整度（0-1）与缺失中文标签列表；未建档返回 0 与全部缺失项。"""

    if profile is None:
        return completeness_from_dict(None)
    return completeness_from_dict(profile_to_dict(profile))


def get_profile(db: Session, user_id: str) -> StudentProfile | None:
    """按 `user_id` 读取当前用户学生档案，天然按主键隔离。"""

    return db.get(StudentProfile, user_id)


def get_profile_payload(db: Session, user_id: str) -> dict[str, Any]:
    """组装档案读取响应 `{profile, completeness, missing_fields}`。"""

    profile = get_profile(db, user_id)
    data = profile_to_dict(profile)
    completeness, missing = completeness_from_dict(data)
    return {
        "profile": data,
        "completeness": completeness,
        "missing_fields": missing,
    }


def update_profile(db: Session, user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """更新当前用户档案：不存在时新建并初始化默认空值；按字段级逻辑合并传入值

    （列表显式 None 清空为 []，字符串去空白后空串存 None），显式 null 清空标量；
    提交后计算完整度，≥0.85 自动联动 profile 进度为 completed、≥0.6 为 pending_completion（只升不降），
    返回最新档案、完整度、缺失项与进度。
    """

    profile = get_profile(db, user_id)
    previously_complete = profile is not None and student_profile_service.is_profile_complete(profile)
    if profile is None:
        now = datetime.now(timezone.utc)
        profile = StudentProfile(user_id=user_id, created_at=now - timedelta(microseconds=1), updated_at=now)
        for field in SCALAR_FIELDS:
            setattr(profile, field, None)
        for field in LIST_FIELDS:
            setattr(profile, field, [])
        db.add(profile)
        db.flush()

    # 已补齐学籍账号禁止通过档案接口把学院/专业清空（否则会退化为待补齐状态）
    if previously_complete:
        for field, label in (("college", "学院"), ("major", "专业")):
            if field in payload:
                value = payload.get(field)
                if value is None or (isinstance(value, str) and not value.strip()):
                    raise AppError(422, "validation_error", f"{label}不能为空", {"field": field})

    # 字段级合并：仅更新请求中出现的字段；显式 null 清空标量或列表，不覆盖未提交的已有内容
    for field, value in payload.items():
        if field in LIST_FIELDS:
            if value is None:
                setattr(profile, field, [])
            else:
                setattr(profile, field, value)
        elif field in SCALAR_FIELDS:
            if isinstance(value, str) and field in {"undergrad_school", "college", "major", "grade", "rank_text", "extra_notes"}:
                value = value.strip() or None
            setattr(profile, field, value)

    profile.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(profile)

    # 完整度自动联动保研进度：≥85% 标记档案已完成，≥60% 标记待完善；只升不降，不覆盖用户手动更高状态
    data = profile_to_dict(profile)
    completeness, missing = completeness_from_dict(data)
    if completeness >= 0.85:
        progress_service.advance_progress(db, user_id, "profile", "completed", "个人档案已较完整")
    elif completeness >= 0.6:
        progress_service.advance_progress(db, user_id, "profile", "pending_completion", "个人档案待补充少量字段")
    progress = progress_service.get_progress_payload(db, user_id)
    return {
        "profile": data,
        "completeness": completeness,
        "missing_fields": missing,
        "progress": progress,
    }
