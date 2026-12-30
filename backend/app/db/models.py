"""数据库表模型：既有用户/档案/对话/进度/服务留痕表与本轮新增的管理员、知识库数据源/条目、
精选链接、同步任务/记录、定位求助发布记录与审计日志表。所有用户态数据均带 user_id 隔离键。"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def utcnow() -> datetime:
    """返回带 UTC 时区的当前时间，作为各表创建/更新时间默认值。"""

    return datetime.now(timezone.utc)


def new_id() -> str:
    """生成 UUID4 字符串作为主键默认值。"""

    return str(uuid.uuid4())


class User(Base):
    """用户表 `users`：主键 id、唯一用户名、PBKDF2 密码哈希与创建/更新时间；不存明文密码。"""

    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class StudentProfile(Base):
    """学生档案表 `student_profile`：以 `user_id` 为主键和外键实现每用户唯一档案，保存学号（全局唯一）、

    姓名、院校、学院、专业、年级、GPA/排名、四六级、科研/论文/竞赛/项目、兴趣方向与目标院校/地域等画像字段。
    学号通过唯一索引 `ux_student_profile_student_no` 保证全局唯一，旧账号该列可为空。
    """

    __tablename__ = "student_profile"
    __table_args__ = (
        Index("ux_student_profile_student_no", "student_no", unique=True),
        Index("ix_student_profile_updated_at", "updated_at"),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    student_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    undergrad_school: Mapped[str | None] = mapped_column(String(128), nullable=True)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    major: Mapped[str | None] = mapped_column(String(128), nullable=True)
    grade: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enrollment_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gpa: Mapped[float | None] = mapped_column(Float, nullable=True)
    gpa_scale: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank_text: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cet4: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cet6: Mapped[int | None] = mapped_column(Integer, nullable=True)
    research_experiences: Mapped[list] = mapped_column(JSON, default=list)
    publications: Mapped[list] = mapped_column(JSON, default=list)
    competitions: Mapped[list] = mapped_column(JSON, default=list)
    projects_internships: Mapped[list] = mapped_column(JSON, default=list)
    interests: Mapped[list] = mapped_column(JSON, default=list)
    target_schools: Mapped[list] = mapped_column(JSON, default=list)
    target_regions: Mapped[list] = mapped_column(JSON, default=list)
    extra_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Conversation(Base):
    """会话表 `conversations`：属于某个 `user_id`，含标题、工作模式与时间戳，是数据隔离边界之一。"""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False, default="新对话")
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="general")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Message(Base):
    """消息表 `messages`：同时记录 `conversation_id` 与 `user_id`，保存角色、内容、模式、引用来源、可信度标记与 meta。"""

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_created_at", "created_at"),
        Index("ix_messages_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    credibility_flags: Mapped[list] = mapped_column(JSON, default=list)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProfileAssessment(Base):
    """个人背景评估持久化表：每个用户只保留最新一份评估结果，再次评估时覆盖更新。"""

    __tablename__ = "profile_assessments"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    assessment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    response: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ProgressItem(Base):
    """保研进度表 `progress_items`：联合主键 `(user_id, key)`，六个固定 key 对应状态与说明。"""

    __tablename__ = "progress_items"
    __table_args__ = (
        Index("ix_progress_items_updated_at", "updated_at"),
        Index("ix_progress_items_user_updated", "user_id", "updated_at"),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_started")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    checklist_state: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ProgressMaterial(Base):
    """保研进度材料表 `progress_materials`：仅所属用户可见的材料元数据，文件本体存 SQLite 同目录 uploads/progress。"""

    __tablename__ = "progress_materials"
    __table_args__ = (
        Index("ix_progress_materials_user_key_deleted", "user_id", "progress_key", "deleted_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    progress_key: Mapped[str] = mapped_column(String(32), nullable=False)
    slot: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False, default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceRun(Base):
    """服务调用留痕表 `service_runs`：记录当前用户调用七项结构化服务的请求与响应快照（JSON），不跨用户查询。"""

    __tablename__ = "service_runs"
    __table_args__ = (
        Index("ix_service_runs_created_at", "created_at"),
        Index("ix_service_runs_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    request: Mapped[dict] = mapped_column(JSON, default=dict)
    response: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ======================================================================================
# 本轮新增表模型（由 create_all 自动创建，不修改既有 6 张表的任何列）
# 约定：主键 UUID4 字符串；时间 UTC；`credential_env_keys` 等字段只保存环境变量“名称”，
# 绝不保存密码、Cookie、Token 等凭证值；联系方式原文只存库，接口响应按策略隐藏/掩码。
# ======================================================================================


class AdminUser(Base):
    """管理员身份表 `admin_users`：与学生 `users` 完全分离，供运营控制台认证与权限控制使用。

    `password_hash` 复用 PBKDF2 哈希，不存明文；`role` 预留角色字段（当前仅 `admin` 全量权限）。
    """

    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="admin")
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class KnowledgeSource(Base):
    """可配置知识库数据源表 `knowledge_sources`：描述飞书多维表格/文档、保研网、导师评价网与手工数据源。

    `source_type` 取值 `feishu_bitable`/`feishu_doc`/`baoyanwang`/`daoshipingjia`/`manual`；
    `config` 仅允许非敏感白名单键，写入前由 credential_service 拦截敏感键；
    `credential_env_keys` 只保存所需环境变量“名称”，不保存凭证值；
    `last_error_*` 仅保存脱敏后的错误码/中文提示与是否可重试。
    """

    __tablename__ = "knowledge_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    credential_env_keys: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(default=True, nullable=False)
    display_status: Mapped[str] = mapped_column(String(16), nullable=False, default="visible")
    sync_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=360)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_status: Mapped[str] = mapped_column(String(16), nullable=False, default="never")
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_retryable: Mapped[bool] = mapped_column(default=False, nullable=False)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class KnowledgeEntry(Base):
    """知识库条目表 `knowledge_entries`：外部数据源缓存与手工条目的统一持久化存储。

    - 唯一约束 `(source_id, external_id)`（手工条目 `source_id` 为空时以 `id` 去重）；
    - 飞书多维表格记录归一字段：`school/college/teacher/research_directions/assessment_result/
      contact_info/notes/reputation/discovery_channel`，未知字段保存在 `extra_fields`，缺失字段记入 `missing_fields`；
    - `contact_info` 原文仅存库供内部最小必要使用，公开/管理接口均不返回原文，仅返回 `contact_masked`；
    - `fetched_at` 为最近一次成功同步（或手工创建）时间，`source_updated_at` 保留来源更新时间；
    - `display_status` 软下架（`hidden`/`offline`），`deleted_at` 标记删除时间，不物理清除来源缓存历史。
    """

    __tablename__ = "knowledge_entries"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_knowledge_entries_source_external"),
        Index("ix_knowledge_entries_public_order", "display_status", "deleted_at", "fetched_at", "updated_at"),
        Index("ix_knowledge_entries_type_status_year", "entry_type", "display_status", "applicable_year"),
        Index("ix_knowledge_entries_source_status", "source_id", "display_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("knowledge_sources.id", ondelete="SET NULL"), nullable=True, index=True
    )
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    school: Mapped[str | None] = mapped_column(String(128), nullable=True)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    teacher: Mapped[str | None] = mapped_column(String(128), nullable=True)
    research_directions: Mapped[list] = mapped_column(JSON, default=list)
    assessment_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reputation: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovery_channel: Mapped[str | None] = mapped_column(String(256), nullable=True)
    extra_fields: Mapped[dict] = mapped_column(JSON, default=dict)
    missing_fields: Mapped[list] = mapped_column(JSON, default=list)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_updated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    confidence_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    display_status: Mapped[str] = mapped_column(String(16), nullable=False, default="visible")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 归一化公开检索文本（小写），由会话事件/启动回填维护，供 SQL 下推关键词匹配
    search_haystack: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CuratedLink(Base):
    """公开精选链接知识库表 `curated_links`：每条含标题、URL、来源说明、适用年份或更新日期、可信度、备注与访问状态。

    URL 仅允许 http/https 且唯一；`access_status` 标注 `public`/`login_required`/`invalid`/`unverified`，
    避免把需登录或失效链接当作可直接访问；种子来自 `CURATED_LINKS_FILE`（仅表为空时导入）。
    """

    __tablename__ = "curated_links"
    __table_args__ = (
        Index("ix_curated_links_public_order", "display_status", "applicable_year", "updated_date", "updated_at"),
        Index("ix_curated_links_kind_status", "entry_kind", "display_status"),
        Index("ix_curated_links_school_status", "school", "display_status"),
        Index("ix_curated_links_mentor_status", "mentor_id", "display_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    url: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    source_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    source_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    access_status: Mapped[str] = mapped_column(String(24), nullable=False, default="public")
    display_status: Mapped[str] = mapped_column(String(16), nullable=False, default="visible")
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 私人评价链接扩展字段（经 ensure_schema_columns 幂等加列）
    school: Mapped[str | None] = mapped_column(String(128), nullable=True)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    teacher: Mapped[str | None] = mapped_column(String(128), nullable=True)
    direction: Mapped[str | None] = mapped_column(String(128), nullable=True)
    degree: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extra_fields: Mapped[dict] = mapped_column(JSON, default=dict)
    import_batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # 评价模块扩展字段（经 ensure_schema_columns 幂等加列）
    entry_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="link")
    builtin_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    homepage_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    public_contact: Mapped[str | None] = mapped_column(String(512), nullable=True)
    manual_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    review_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    mentor_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    # 归一化过滤影子列（与公开筛选语义一致），由会话事件/启动回填维护
    school_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    college_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    teacher_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    direction_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_haystack: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SyncTask(Base):
    """同步任务配置表 `sync_tasks`：每个数据源可配置手动/定时同步、启用状态与间隔（分钟，>=5）。"""

    __tablename__ = "sync_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(default=True, nullable=False)
    trigger_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=360)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(16), nullable=False, default="never")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SyncRecord(Base):
    """同步记录表 `sync_records`：记录每次同步的时间、来源、触发方式、条目计数、变更摘要与脱敏失败原因。

    `error_message` 经脱敏后保存；凭证、Cookie、Token 绝不写入本表；`manual_action_hint` 给出可人工处理的指引。
    """

    __tablename__ = "sync_records"
    __table_args__ = (
        Index("ix_sync_records_started_at", "started_at"),
        Index("ix_sync_records_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sync_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_sources.id", ondelete="SET NULL"), nullable=True, index=True
    )
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    items_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_offline: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(default=False, nullable=False)
    manual_action_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PublishRecord(Base):
    """定位求助发布记录表 `publish_records`：保存草稿、预览确认、发布结果与人工回执。

    `mode=manual_redirect` 时状态只流转到 `manual_pending`/`recorded_manual`，绝不自动标记 `succeeded`；
    `mode=api` 时成功才置 `succeeded` 并保存 `external_url`/`receipt_code`。
    `user_id` 与 `created_by_admin_id` 用于区分学生本人记录与管理员代建记录。
    """

    __tablename__ = "publish_records"
    __table_args__ = (
        Index("ix_publish_records_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    contact_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_site_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="manual_redirect")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    external_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    receipt_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    result_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retryable: Mapped[bool] = mapped_column(default=False, nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_receipt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class VoteSubmissionRecord(Base):
    """保研定位投稿映射表 `vote_explore_submissions`：保存学生投稿与站点投稿编号的对应关系。

    - `payload_json` 仅保存用户本人的结构化投稿内容，不含 Hash/Cookie/令牌/幂等请求号；
    - `site_submission_id` 仅在 `status="forwarded"` 时写入，未成功/结果未知时保持为空；
    - 本表语义仅限「本地投稿 ↔ 站点投稿编号映射」，与既有 `PublishRecord` 发布记录完全隔离。
    """

    __tablename__ = "vote_explore_submissions"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id", name="uq_vote_explore_submission_user_request"),
        Index("ix_vote_explore_submission_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    client_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    site_base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    site_submission_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="submitting")
    adapter_name: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    forwarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RuntimeConfig(Base):
    """运行期配置表 `runtime_configs`：运营控制台写入的客户端运行配置持久化。

    非密钥配置保存 `value_json`；密钥类只保存 Fernet 密文 `secret_ciphertext`（`value_json` 恒为 NULL），
    接口与日志均不回显明文。`key` 使用小写 snake_case 字段名，与 `Settings` 字段一一对应。
    """

    __tablename__ = "runtime_configs"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[object | None] = mapped_column(JSON, nullable=True)
    is_secret: Mapped[bool] = mapped_column(default=False, nullable=False)
    secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_by_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AuditLog(Base):
    """关键操作审计日志表 `audit_logs`：记录登录、配置变更、同步、发布、删除等操作。

    `detail` 仅保存脱敏白名单字段，不记录密码、令牌、Cookie 或完整个人联系方式。
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False, default="system")
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LLMUsageRecord(Base):
    """模型 API 调用用量记录表 `llm_usage_records`：仅记录调用元数据与 token 用量。

    不保存任何 prompt/响应正文、API Key 或 Authorization 头；由 `Base.metadata.create_all` 追加建表。
    """

    __tablename__ = "llm_usage_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai_compatible")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    feature: Mapped[str] = mapped_column(String(64), nullable=False, default="chat")
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_estimated: Mapped[bool] = mapped_column(default=False, nullable=False)
    degraded: Mapped[bool] = mapped_column(default=False, nullable=False)
    fallback_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class CrawlTask(Base):
    """一键抓取任务表 `crawl_tasks`：记录任务状态、阶段进度、来源参数与候选计数快照。"""

    __tablename__ = "crawl_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_schools: Mapped[list] = mapped_column(JSON, default=list)
    source_flags: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_phase: Mapped[str | None] = mapped_column(String(32), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    counts_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CrawlStep(Base):
    """抓取任务步骤表 `crawl_steps`：每个阶段的步骤状态、时间与脱敏中文进度说明。"""

    __tablename__ = "crawl_steps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("crawl_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="prepare")
    step_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CrawlCandidate(Base):
    """抓取候选链接表 `crawl_candidates`：四类核验结果与公开落位记录；无公开接口。"""

    __tablename__ = "crawl_candidates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("crawl_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")
    source_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    source_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    candidate_url: Mapped[str] = mapped_column(String(512), nullable=False, default="", index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    school: Mapped[str | None] = mapped_column(String(128), nullable=True)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    policy_type: Mapped[str] = mapped_column(String(32), nullable=False, default="other")
    published_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_by: Mapped[str] = mapped_column(String(16), nullable=False, default="rule")
    llm_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    verification_json: Mapped[dict] = mapped_column(JSON, default=dict)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    curated_link_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    entry_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AdmissionNotice(Base):
    """招生名录表 `admission_notices`：统一承载本地迁移、旧同步缓存迁移与保研网新拉取的夏令营/预推免名录。"""

    __tablename__ = "admission_notices"
    __table_args__ = (
        UniqueConstraint("source_type", "external_id", name="uq_admission_notice_source_external"),
        Index("ix_admission_notice_type", "type"),
        Index("ix_admission_notice_year", "applicable_year"),
        Index("ix_admission_notice_published", "published_at"),
        Index("ix_admission_notice_status", "display_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_type: Mapped[str] = mapped_column(String(24), nullable=False, default="local")
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False, default="general")
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    school: Mapped[str | None] = mapped_column(String(128), nullable=True)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    majors: Mapped[list] = mapped_column(JSON, default=list)
    research_directions: Mapped[list] = mapped_column(JSON, default=list)
    materials: Mapped[list] = mapped_column(JSON, default=list)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    requirements_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    registration_start: Mapped[str | None] = mapped_column(String(32), nullable=True)
    registration_end: Mapped[str | None] = mapped_column(String(32), nullable=True)
    event_start: Mapped[str | None] = mapped_column(String(32), nullable=True)
    event_end: Mapped[str | None] = mapped_column(String(32), nullable=True)
    published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    official_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra_fields: Mapped[dict] = mapped_column(JSON, default=dict)
    missing_fields: Mapped[list] = mapped_column(JSON, default=list)
    credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    confidence_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    display_status: Mapped[str] = mapped_column(String(16), nullable=False, default="visible")
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_updated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AdmissionPullRun(Base):
    """保研网名录拉取记录表 `admission_pull_runs`：仅保存状态、计数与脱敏错误，不保存任何凭证。"""

    __tablename__ = "admission_pull_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running", index=True)
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    items_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(default=False, nullable=False)
    manual_action_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ImportedMentor(Base):
    """导入导师表 `imported_mentors`：一次性导入的导师数据，与既有静态导师合并展示、不删除既有条目。"""

    __tablename__ = "imported_mentors"
    __table_args__ = (
        UniqueConstraint("source_name", "external_id", name="uq_imported_mentor_source_external"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_name: Mapped[str] = mapped_column(String(128), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    school: Mapped[str] = mapped_column(String(128), nullable=False)
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    research_interests: Mapped[list] = mapped_column(JSON, default=list)
    lab: Mapped[str | None] = mapped_column(String(256), nullable=True)
    recent_publications: Mapped[list] = mapped_column(JSON, default=list)
    public_contact: Mapped[str | None] = mapped_column(Text, nullable=True)
    recruitment_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_source: Mapped[str | None] = mapped_column(String(512), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_fields: Mapped[dict] = mapped_column(JSON, default=dict)
    missing_fields: Mapped[list] = mapped_column(JSON, default=list)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_url_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    confidence_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    import_batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    display_status: Mapped[str] = mapped_column(String(16), nullable=False, default="visible")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class StudentVoteHash(Base):
    """学生账号绑定的保研定位站点 Hash：仅保存 Fernet 密文，每位学生最多一条绑定记录。"""

    __tablename__ = "student_vote_hashes"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    site_base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    hash_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    hash_source: Mapped[str] = mapped_column(String(24), nullable=False, default="register")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_by_username: Mapped[str | None] = mapped_column(String(64), nullable=True)


class FeedbackRecord(Base):
    """学生反馈表 `feedback_records`：记录学生提交的文字反馈、处理状态与管理员处理备注。

    状态取值 `pending`/`in_progress`/`resolved`/`closed`，仅 `resolved` 视为已解决；
    `user_id` 为数据隔离键，学生接口始终按当前登录用户过滤，绝不跨用户返回。
    """

    __tablename__ = "feedback_records"
    __table_args__ = (
        Index("ix_feedback_records_user_created", "user_id", "created_at"),
        Index("ix_feedback_records_status_updated", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    images: Mapped[list] = mapped_column(JSON, default=list)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    handled_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AboutContent(Base):
    """关于页内容表 `about_contents`：单行记录（id 固定为 `default`），保存打赏说明与两类二维码元数据。

    图片文件存放在 SQLite 同数据目录下的 `uploads/about/`，`*_filename` 仅为服务端生成的版本化文件名；
    不保存客户端文件名或对外暴露文件系统路径。
    """

    __tablename__ = "about_contents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default="default")
    donation_text: Mapped[str] = mapped_column(Text, nullable=False)
    payment_qr_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payment_qr_mime: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_qr_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payment_qr_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    community_qr_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    community_qr_mime: Mapped[str | None] = mapped_column(String(64), nullable=True)
    community_qr_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    community_qr_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_by_admin_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MentorSyncJob(Base):
    """导师公开信息同步任务表 `mentor_sync_jobs`：保存范围、模式、降级原因、进度统计与状态机。"""

    __tablename__ = "mentor_sync_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    requested_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="rule")
    effective_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="rule")
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False, default="all")
    scope_json: Mapped[dict] = mapped_column(JSON, default=dict)
    llm_degraded_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_of_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    counts_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    pause_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    interrupt_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MentorSyncJobUnit(Base):
    """任务单元表 `mentor_sync_job_units`：每个学校/学院单元的状态、断点与统计。"""

    __tablename__ = "mentor_sync_job_units"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("mentor_sync_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_key: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    school: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    college: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    seed_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checkpoint_json: Mapped[dict] = mapped_column(JSON, default=dict)
    gaps_json: Mapped[list] = mapped_column(JSON, default=list)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    profile_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MentorSyncTargetState(Base):
    """目标聚合状态表 `mentor_sync_target_states`：控制台展示各学校/学院最近状态与累计数量。"""

    __tablename__ = "mentor_sync_target_states"

    target_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    school: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    college: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    last_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    last_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gap_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fetched_mentor_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MentorSyncCandidate(Base):
    """导师同步候选表 `mentor_sync_candidates`：规则校验结果、证据与人工审核状态。"""

    __tablename__ = "mentor_sync_candidates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    unit_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    school: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    college: Mapped[str | None] = mapped_column(String(128), nullable=True)
    department: Mapped[str | None] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    research_interests_json: Mapped[list] = mapped_column(JSON, default=list)
    public_contact: Mapped[str | None] = mapped_column(String(512), nullable=True)
    profile_source: Mapped[str | None] = mapped_column(String(512), nullable=True)
    homepage_status: Mapped[str] = mapped_column(String(32), nullable=False, default="missing")
    homepage_source: Mapped[str | None] = mapped_column(String(256), nullable=True)
    homepage_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_collected_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    applicable_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    credibility: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_verification")
    confidence_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_source: Mapped[str] = mapped_column(String(16), nullable=False, default="rule")
    llm_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    evidence_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    evidence_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    field_evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    raw_facts_json: Mapped[dict] = mapped_column(JSON, default=dict)
    validation_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_review", index=True)
    manual_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MentorSyncGap(Base):
    """导师同步缺口表 `mentor_sync_gaps`：失败与缺口清单（URL 已去除查询串）。"""

    __tablename__ = "mentor_sync_gaps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    unit_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    school: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    college: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    target_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="missing")
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reason_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MentorSyncImportBatch(Base):
    """导师 CSV 重新导入批次表 `mentor_sync_import_batches`。"""

    __tablename__ = "mentor_sync_import_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="upsert_new")
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conflicts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors_json: Mapped[list] = mapped_column(JSON, default=list)
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExperienceSyncRun(Base):
    """经验分享外链同步任务表 `experience_sync_runs`：记录公开文章扫描、外链提取与发布统计。"""

    __tablename__ = "experience_sync_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    operator_admin_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_stage: Mapped[str] = mapped_column(String(32), nullable=False, default="prepare")
    articles_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_scanned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_with_links: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    links_published: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    links_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gaps_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    stats_json: Mapped[dict] = mapped_column(JSON, default=dict)
    gaps_json: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ======================================================================================
# 归一检索影子列维护：任何 ORM 新增/修改都同步刷新影子列，并在 flush 时递增数据版本
# 使同事务内后续查询（如新增评价后重算评价编号）不会读到旧缓存。
# ======================================================================================
from sqlalchemy import event as _sa_event  # noqa: E402
from sqlalchemy.orm import Session as _OrmSession  # noqa: E402

from app.db.search_normalizer import curated_shadow_values as _curated_shadow_values  # noqa: E402
from app.db.search_normalizer import entry_search_haystack as _entry_search_haystack  # noqa: E402


@_sa_event.listens_for(_OrmSession, "before_flush")
def _populate_search_shadow_columns(session, _flush_context, _instances):  # pragma: no cover - ORM 回调
    touched = False
    for obj in list(session.new) + list(session.dirty):
        if isinstance(obj, KnowledgeEntry):
            obj.search_haystack = _entry_search_haystack(obj)
            touched = True
        elif isinstance(obj, CuratedLink):
            shadows = _curated_shadow_values(obj)
            obj.school_norm = shadows["school_norm"]
            obj.college_norm = shadows["college_norm"]
            obj.teacher_norm = shadows["teacher_norm"]
            obj.direction_norm = shadows["direction_norm"]
            obj.tags_norm = shadows["tags_norm"]
            obj.search_haystack = shadows["search_haystack"]
            touched = True
    deleted_knowledge = any(
        isinstance(obj, (KnowledgeEntry, CuratedLink))
        for obj in list(getattr(session, "deleted", ()))
    )
    # 仅当知识条目/精选评价本身变化时递增数据版本；用户、配置等无关表写入
    # 不应使 4.2 万条评价的导师映射缓存整体失效，否则公开检索会反复出现数秒延迟。
    if touched or deleted_knowledge:
        from app.db.session import bump_data_revision

        bump_data_revision()
