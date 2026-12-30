from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import USERNAME_RE

MAX_LIST_ITEMS = 50
MAX_TEXT_ITEMS_LENGTH = 128
MAX_DICT_JSON_BYTES = 65_536
MAX_DICT_DEPTH = 5
MAX_DICT_KEYS = 200


def _check_depth(value: Any, depth: int = 0) -> None:
    """递归校验任意嵌套结构深度，超过上限抛出 ValueError（由 Pydantic 转为 422）。"""

    if depth > MAX_DICT_DEPTH:
        raise ValueError("嵌套层级过深")
    if isinstance(value, dict):
        for item in value.values():
            _check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_depth(item, depth + 1)


def _validate_free_dict(value: Any, field_name: str) -> Any:
    """校验自由结构 dict 的键数、序列化大小与嵌套深度，避免超大嵌套载荷。"""

    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} 需为对象")
    if len(value) > MAX_DICT_KEYS:
        raise ValueError(f"{field_name} 字段数量超过上限")
    _check_depth(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 仅支持可 JSON 序列化的值") from exc
    if len(encoded.encode("utf-8")) > MAX_DICT_JSON_BYTES:
        raise ValueError(f"{field_name} 内容体积超过上限")
    return value


def _validate_string_list(value: Any, field_name: str) -> Any:
    """校验字符串列表的条数与单项长度上限。"""

    if value is None:
        return None
    if len(value) > MAX_LIST_ITEMS:
        raise ValueError(f"{field_name} 最多 {MAX_LIST_ITEMS} 项")
    for item in value:
        if len(item) > MAX_TEXT_ITEMS_LENGTH:
            raise ValueError(f"{field_name} 单项长度不能超过 {MAX_TEXT_ITEMS_LENGTH} 字符")
    return value


def _validate_item_list(value: Any, field_name: str) -> Any:
    """校验对象列表的条数、单项大小与嵌套深度上限。"""

    if value is None:
        return None
    if len(value) > MAX_LIST_ITEMS:
        raise ValueError(f"{field_name} 最多 {MAX_LIST_ITEMS} 项")
    for item in value:
        _check_depth(item)
        try:
            encoded = json.dumps(item, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} 仅支持可 JSON 序列化的条目") from exc
        if len(encoded.encode("utf-8")) > MAX_DICT_JSON_BYTES:
            raise ValueError(f"{field_name} 单条内容体积超过上限")
    return value


STUDENT_NO_RE = re.compile(r"^[A-Z0-9]{4,24}$")
FULL_NAME_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z ·]*[\u4e00-\u9fffA-Za-z]$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def _validate_student_no(value: Any) -> str:
    """学号校验与归一化：去首尾空白、转大写，仅允许 4-24 位 ASCII 字母或数字。"""

    if value is None or not isinstance(value, str) or not value.strip():
        raise ValueError("请填写学号")
    normalized = value.strip().upper()
    if not STUDENT_NO_RE.match(normalized):
        raise ValueError("学号需为 4-24 位字母或数字")
    return normalized


def _validate_full_name(value: Any) -> str:
    """姓名校验：去首尾空白，2-32 个字符，仅支持中文、字母、空格与间隔号 ·。"""

    if value is None or not isinstance(value, str) or not value.strip():
        raise ValueError("请填写姓名")
    normalized = value.strip()
    if _CONTROL_CHAR_RE.search(normalized):
        raise ValueError("姓名需为 2-32 个字符，仅支持中文、字母、空格与·")
    if not 2 <= len(normalized) <= 32 or not FULL_NAME_RE.match(normalized):
        raise ValueError("姓名需为 2-32 个字符，仅支持中文、字母、空格与·")
    return normalized


def _validate_college(value: Any) -> str:
    """学院校验：去首尾空白，2-64 个字符，拒绝控制字符与纯空白。"""

    if value is None or not isinstance(value, str) or not value.strip():
        raise ValueError("请填写学院")
    normalized = value.strip()
    if _CONTROL_CHAR_RE.search(normalized):
        raise ValueError("学院需为 2-64 个字符")
    if not 2 <= len(normalized) <= 64:
        raise ValueError("学院需为 2-64 个字符")
    return normalized


def _validate_major(value: Any) -> str:
    """专业校验：去首尾空白，2-64 个字符，拒绝控制字符与纯空白。"""

    if value is None or not isinstance(value, str) or not value.strip():
        raise ValueError("请填写专业")
    normalized = value.strip()
    if _CONTROL_CHAR_RE.search(normalized):
        raise ValueError("专业需为 2-64 个字符")
    if not 2 <= len(normalized) <= 64:
        raise ValueError("专业需为 2-64 个字符")
    return normalized


class StudentRequiredFieldsMixin(BaseModel):
    """注册与补录共用的学号、学院、专业、姓名四字段校验模型。"""

    model_config = ConfigDict(validate_default=True)

    student_no: str = Field(default="")
    college: str = Field(default="")
    major: str = Field(default="")
    full_name: str = Field(default="")

    @field_validator("student_no", mode="before")
    @classmethod
    def validate_student_no(cls, value: Any) -> str:
        """校验并归一化学号（大写、全局唯一由接口层检查）。"""

        return _validate_student_no(value)

    @field_validator("college", mode="before")
    @classmethod
    def validate_college(cls, value: Any) -> str:
        """校验学院名称非空与长度。"""

        return _validate_college(value)

    @field_validator("major", mode="before")
    @classmethod
    def validate_major(cls, value: Any) -> str:
        """校验专业名称非空与长度。"""

        return _validate_major(value)

    @field_validator("full_name", mode="before")
    @classmethod
    def validate_full_name(cls, value: Any) -> str:
        """校验姓名非空、长度与字符范围。"""

        return _validate_full_name(value)


class RegisterInput(StudentRequiredFieldsMixin):
    """注册请求模型：学号/学院/专业/姓名必填，用户名去除首尾空白后非空且不超过 32 位，密码 8-128 位。"""

    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        """去除首尾空白并按 `USERNAME_RE` 校验用户名格式，不合法抛出校验错误（422）。"""

        value = value.strip()
        if not USERNAME_RE.match(value):
            raise ValueError("用户名需为 1-32 个非空字符，且不能包含换行或控制字符")
        return value


class CompleteProfileInput(StudentRequiredFieldsMixin):
    """老用户学籍补齐请求模型：仅包含学号、学院、专业、姓名四字段。"""


class LoginInput(BaseModel):
    """登录请求模型：用户名与密码非空（长度上限 32/128）。"""

    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordInput(BaseModel):
    """学生修改密码请求模型：当前密码 1-128 位，新密码 8-128 位（与注册规则一致）。"""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    """用户响应模型：返回账号与学籍安全字段及补齐状态，不返回密码哈希。"""

    id: str
    username: str
    created_at: datetime
    student_no: str | None = None
    full_name: str | None = None
    college: str | None = None
    major: str | None = None
    requires_profile_completion: bool = False
    missing_required_fields: list[str] = Field(default_factory=list)


class AuthResponse(BaseModel):
    """认证响应模型：JWT `token` 与用户信息 `user`。"""

    token: str
    user: UserOut


class ProfileInput(BaseModel):
    """学生档案更新请求模型：全部字段可选；GPA/排名/四六级带取值范围约束，列表字段支持显式 null 清空。"""

    undergrad_school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    major: str | None = Field(default=None, max_length=128)
    grade: str | None = Field(default=None, max_length=64)
    enrollment_year: int | None = None
    gpa: float | None = Field(default=None, ge=0, le=100)
    gpa_scale: float | None = Field(default=None, gt=0, le=100)
    rank_percent: float | None = Field(default=None, ge=0, le=100)
    rank_text: str | None = Field(default=None, max_length=128)
    cet4: int | None = Field(default=None, ge=0, le=750)
    cet6: int | None = Field(default=None, ge=0, le=750)
    research_experiences: list[dict[str, Any]] | None = None
    publications: list[dict[str, Any]] | None = None
    competitions: list[dict[str, Any]] | None = None
    projects_internships: list[dict[str, Any]] | None = None
    interests: list[str] | None = None
    target_schools: list[str] | None = None
    target_regions: list[str] | None = None
    extra_notes: str | None = Field(default=None, max_length=4000)

    @field_validator("research_experiences", "publications", "competitions", "projects_internships")
    @classmethod
    def validate_item_lists(cls, value: Any, info) -> Any:
        """限制经历/成果类列表的条数、单项体积与嵌套深度。"""
        return _validate_item_list(value, info.field_name)

    @field_validator("interests", "target_schools", "target_regions")
    @classmethod
    def validate_str_lists(cls, value: Any, info) -> Any:
        """限制兴趣/院校/地域列表的条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class ConversationUpdate(BaseModel):
    """会话重命名请求模型：标题 1-80 字符。"""

    title: str = Field(min_length=1, max_length=80)


ChatMode = Literal[
    "general", "policy", "profile", "positioning", "admissions", "mentor", "email", "planning"
]


class ChatRequest(BaseModel):
    """统一对话请求模型：可选 conversation_id、mode（八种模式枚举）、非空 message（≤4000）、可选 filters/context。"""

    conversation_id: str | None = None
    mode: ChatMode = "general"
    message: str = Field(min_length=1, max_length=4000)
    filters: dict[str, Any] | None = None
    context: dict[str, Any] | None = None

    @field_validator("filters", "context")
    @classmethod
    def validate_free_dicts(cls, value: Any, info) -> Any:
        """限制 filters/context 自由结构的键数、大小与嵌套深度。"""
        return _validate_free_dict(value, info.field_name)


class ProfileAssessInput(BaseModel):
    """背景评估请求模型：可选 message 与 `profile_override`（仅临时参与计算，不写入数据库）。"""

    message: str | None = Field(default=None, max_length=2000)
    profile_override: dict[str, Any] | None = None

    @field_validator("profile_override")
    @classmethod
    def validate_override(cls, value: Any, info) -> Any:
        """限制 profile_override 自由结构的键数、大小与嵌套深度。"""
        return _validate_free_dict(value, info.field_name)


class PolicyAnalyzeInput(BaseModel):
    """政策分析请求模型：可选学院、政策年份（2015-2100）与问题文本。"""

    college: str | None = Field(default=None, max_length=128)
    policy_year: int | None = Field(default=None, ge=2015, le=2100)
    question: str | None = Field(default=None, max_length=2000)


class PositioningInput(BaseModel):
    """院校定位请求模型：可选地域/兴趣/意向院校与返回数量 limit（1-20，默认 6）。"""

    target_region: list[str] | None = None
    research_interests: list[str] | None = None
    preferred_schools: list[str] | None = None
    limit: int = Field(default=6, ge=1, le=20)

    @field_validator("target_region", "research_interests", "preferred_schools")
    @classmethod
    def validate_positioning_lists(cls, value: Any, info) -> Any:
        """限制定位请求中的字符串列表条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class AdmissionsSearchInput(BaseModel):
    """招生检索请求模型：类型、学校、学院、专业、年份、关键词、截止日期与 limit（1-50）。"""

    type: Literal["camp", "pre_recommend", "general"] | None = None
    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    major: str | None = Field(default=None, max_length=128)
    year: int | None = Field(default=None, ge=2015, le=2100)
    keyword: str | None = Field(default=None, max_length=200)
    deadline_after: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=20, ge=1, le=50)


class MentorMatchInput(BaseModel):
    """导师匹配请求模型：学校、学院、研究兴趣、指定导师 id 与 limit（1-20，默认 5）。"""

    school: str | None = Field(default=None, max_length=128)
    college: str | None = Field(default=None, max_length=128)
    research_interests: list[str] | None = None
    mentor_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)

    @field_validator("research_interests")
    @classmethod
    def validate_mentor_interests(cls, value: Any, info) -> Any:
        """限制导师匹配请求中的研究兴趣列表条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class EmailDraftInput(BaseModel):
    """套磁邮件请求模型：导师信息（可来自知识库或用户手动填写）、语言 zh/en、语气、长度与可选重点/补充要求。"""

    mentor_id: str | None = Field(default=None, max_length=64)
    mentor_name: str | None = Field(default=None, max_length=64)
    mentor_homepage: str | None = Field(default=None, max_length=500)
    mentor_college: str | None = Field(default=None, max_length=128)
    mentor_research_interests: list[str] | None = None
    school: str | None = Field(default=None, max_length=128)
    language: Literal["zh", "en"] = "zh"
    tone: Literal["formal", "natural", "concise"] = "formal"
    length: Literal["short", "medium", "long"] = "medium"
    focus: str | None = Field(default=None, max_length=1000)
    custom_instructions: str | None = Field(default=None, max_length=2000)

    @field_validator("mentor_research_interests")
    @classmethod
    def validate_mentor_research_interests(cls, value: Any, info) -> Any:
        """限制用户填写的导师研究方向条数与单项长度。"""
        return _validate_string_list(value, info.field_name)


class PlanningInput(BaseModel):
    """长期规划请求模型：时间范围 horizon（当前学期/一年/本科全程）与可选问题。"""

    horizon: Literal["current_semester", "one_year", "full_undergrad"] = "one_year"
    message: str | None = Field(default=None, max_length=2000)


class ProgressUpdateInput(BaseModel):
    """进度更新请求模型：可选状态枚举、不超过 500 字的说明与清单勾选状态。"""

    status: Literal["not_started", "in_progress", "pending_completion", "completed"] | None = None
    summary: str | None = Field(default=None, max_length=500)
    checklist_state: dict[str, Any] | None = None


class ProgressChecklistInput(BaseModel):
    """进度清单勾选请求模型：checked 为 `{清单项key: bool}`。"""

    checked: dict[str, Any]
