"""知识条目 Pydantic 数据模型与校验。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.credibility import VALID_CREDIBILITIES


class SourceInfo(BaseModel):
    """来源信息模型：`name` 必填，另支持 url/published_at/collected_at/note 等可选溯源字段（extra=allow）。"""

    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1, max_length=200)
    url: str | None = None
    published_at: str | None = None
    collected_at: str | None = None
    note: str | None = None


class BaseKnowledgeItem(BaseModel):
    """知识条目通用字段与校验：id 长度 3-80、title、五类 credibility 枚举、

    `applicable_year`（2000-2100 或 None）、必填 source 与 confidence_note、tags、updated_at。
    """

    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=3, max_length=80)
    title: str = Field(min_length=1, max_length=300)
    credibility: str
    applicable_year: int | None = None
    source: SourceInfo
    confidence_note: str = Field(min_length=1, max_length=1000)
    tags: list[str] = Field(default_factory=list)
    updated_at: str = Field(min_length=8, max_length=32)

    @field_validator("credibility")
    @classmethod
    def validate_credibility(cls, value: str) -> str:
        """校验 `credibility` 必须属于五类可信度枚举，否则抛出 ValueError 使该条目被跳过。"""

        if value not in VALID_CREDIBILITIES:
            raise ValueError(f"非法可信度标记: {value}")
        return value

    @field_validator("applicable_year")
    @classmethod
    def validate_year(cls, value: int | None) -> int | None:
        """校验 `applicable_year` 必须为空或位于 2000–2100 合理年份区间。"""

        if value is not None and not (2000 <= value <= 2100):
            raise ValueError("applicable_year 超出合理范围")
        return value


class PolicyClause(BaseModel):
    """政策条款模型：`topic` 主题、`text` 条款正文与可选 `article_no` 条款号。"""

    model_config = ConfigDict(extra="allow")

    topic: str
    text: str
    article_no: str | None = None


NOTICE_KINDS = {"recommendation", "acceptance", "general"}
COM_TYPES = {"strong", "weak", "mixed", "unknown"}
COM_SOURCES = {"department_review", "official_policy", "manual"}


class PolicyItem(BaseKnowledgeItem):
    """政策条目模型：增加 scope（school/college）、school、college、必填 policy_year、document_title、clauses 与 summary。"""

    scope: str
    school: str
    college: str | None = None
    policy_year: int
    document_title: str | None = None
    clauses: list[PolicyClause] = Field(default_factory=list)
    summary: str | None = None
    notice_kind: str | None = None

    @field_validator("scope")
    @classmethod
    def validate_scope(cls, value: str) -> str:
        """校验 `scope` 仅支持 school 或 college。"""

        if value not in {"school", "college"}:
            raise ValueError("scope 仅支持 school 或 college")
        return value

    @field_validator("notice_kind")
    @classmethod
    def validate_notice_kind(cls, value: str | None) -> str | None:
        """校验可选 `notice_kind` 仅支持 recommendation/acceptance/general，空值兼容旧数据。"""

        if value is None:
            return None
        text = str(value).strip().lower()
        if text not in NOTICE_KINDS:
            raise ValueError("notice_kind 仅支持 recommendation/acceptance/general")
        return text


class UniversityItem(BaseKnowledgeItem):
    """院校条目模型：school、region、tier_tags（仅供标签展示）、colleges 列表与 campus。"""

    school: str
    region: str | None = None
    tier_tags: list[str] = Field(default_factory=list)
    colleges: list[dict[str, Any]] = Field(default_factory=list)
    campus: str | None = None

    @field_validator("colleges")
    @classmethod
    def validate_colleges_com_fields(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """校验学院强弱 com 字段枚举与来源链接协议；非法值拒绝条目，不伪造 strong/weak。"""

        for college in value or []:
            if not isinstance(college, dict):
                raise ValueError("colleges 条目必须为对象")
            com_type = college.get("com_type")
            if com_type is not None and com_type != "" and com_type not in COM_TYPES:
                raise ValueError(f"com_type 非法: {com_type}")
            com_source = college.get("com_source")
            if com_source is not None and com_source != "" and com_source not in COM_SOURCES:
                raise ValueError(f"com_source 非法: {com_source}")
            com_url = college.get("com_source_url")
            if com_url not in (None, "") and not str(com_url).startswith(("http://", "https://")):
                raise ValueError("com_source_url 仅支持 http/https")
        return value


class CampItem(BaseKnowledgeItem):
    """夏令营/预推免/推免通知条目模型：type、school、college、majors、research_directions、

    时间字段、materials、official_url、published_at；日期缺失保持 None 不推测。
    """

    type: str
    school: str
    college: str | None = None
    majors: list[str] = Field(default_factory=list)
    research_directions: list[str] = Field(default_factory=list)
    requirements_text: str | None = None
    registration_start: str | None = None
    registration_end: str | None = None
    event_start: str | None = None
    event_end: str | None = None
    materials: list[str] = Field(default_factory=list)
    official_url: str | None = None
    published_at: str | None = None

    @field_validator("type")
    @classmethod
    def validate_type(cls, value: str) -> str:
        """校验 `type` 仅支持 camp / pre_recommend / general。"""

        if value not in {"camp", "pre_recommend", "general"}:
            raise ValueError("type 仅支持 camp / pre_recommend / general")
        return value


class MentorItem(BaseKnowledgeItem):
    """导师条目模型：name、school、college、title、research_interests、lab、recent_publications、

    public_contact、recruitment_info、profile_source；缺失公开信息保持 None/空数组。
    """

    name: str
    school: str
    college: str | None = None
    title: str | None = None
    research_interests: list[str] = Field(default_factory=list)
    lab: str | None = None
    recent_publications: list[dict[str, Any]] = Field(default_factory=list)
    public_contact: str | None = None
    recruitment_info: str | None = None
    profile_source: str | None = None
    summary: str | None = None
    homepage_status: str | None = None
    homepage_source: str | None = None
    homepage_note: str | None = None
