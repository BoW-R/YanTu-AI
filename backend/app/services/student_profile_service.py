"""学生学籍四字段状态服务：学号、学院、专业、姓名是否完整的统一判定。

字段来自 `student_profile`（复用既有 `college`/`major`，新增 `student_no`/`full_name`）。
不落库冗余的“已补齐”布尔标记，统一按四字段是否全部非空派生，避免状态漂移。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.db.models import StudentProfile

# 固定顺序：与 UserOut.missing_required_fields、前端提示顺序保持一致
REQUIRED_PROFILE_FIELDS: list[tuple[str, str]] = [
    ("student_no", "学号"),
    ("college", "学院"),
    ("major", "专业"),
    ("full_name", "姓名"),
]
REQUIRED_PROFILE_FIELD_KEYS = [key for key, _label in REQUIRED_PROFILE_FIELDS]


def clean_text(value: Any) -> str | None:
    """将字段值去首尾空白；None、非字符串或空白串统一返回 None。"""

    if value is None or not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def normalized_student_no(value: Any) -> str | None:
    """归一化学号（去空白并转大写），用于判重与展示。"""

    cleaned = clean_text(value)
    return cleaned.upper() if cleaned else None


def profile_field_values(profile: StudentProfile | None) -> dict[str, str | None]:
    """提取学籍四字段的安全展示值（去空白；缺省 None）。"""

    if profile is None:
        return {key: None for key in REQUIRED_PROFILE_FIELD_KEYS}
    return {
        "student_no": normalized_student_no(profile.student_no),
        "college": clean_text(profile.college),
        "major": clean_text(profile.major),
        "full_name": clean_text(profile.full_name),
    }


def required_fields_status(profile: StudentProfile | None) -> tuple[bool, list[str], dict[str, str | None]]:
    """返回 (requires_profile_completion, missing_required_fields, values)。

    缺少任一字段（含无档案行/空白值/仅部分旧字段）即判定为需要补齐。
    """

    values = profile_field_values(profile)
    missing = [key for key in REQUIRED_PROFILE_FIELD_KEYS if not values.get(key)]
    return bool(missing), missing, values


def get_profile(db: Session, user_id: str) -> StudentProfile | None:
    """按 user_id 读取学生档案（主键隔离）。"""

    return db.get(StudentProfile, user_id)


def is_profile_complete(profile: StudentProfile | None) -> bool:
    """学籍四字段是否全部非空。"""

    requires, _missing, _values = required_fields_status(profile)
    return not requires
