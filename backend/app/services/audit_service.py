"""审计日志服务：写入运营控制台关键操作记录并做脱敏处理。

动作常量覆盖登录成功/失败、管理员改密、配置与条目/链接增删改下架、同步触发与结果、发布预览/确认/结果/回执。
`detail` 仅保存白名单字段，字符串统一经 `redact_sensitive` 清洗，避免密码、令牌、Cookie 进入审计表。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.services import contact_service
from app.services.credential_service import _is_secret_key, redact_sensitive

# 审计动作常量：与路由层写入保持一致，便于查询与测试断言
ACTION_ADMIN_LOGIN = "admin.login"
ACTION_ADMIN_LOGIN_FAILED = "admin.login_failed"
ACTION_ADMIN_CHANGE_PASSWORD = "admin.change_password"
ACTION_ADMIN_UPDATE_USERNAME = "admin.update_username"
ACTION_RUNTIME_CONFIG_UPDATE = "runtime_config.update"
ACTION_VOTE_EXPLORE_LOGIN = "vote_explore.login"
ACTION_VOTE_EXPLORE_REGISTER = "vote_explore.register"
ACTION_VOTE_EXPLORE_LOGOUT = "vote_explore.logout"
ACTION_VOTE_EXPLORE_VOTE = "vote_explore.vote"
ACTION_VOTE_EXPLORE_LIKE = "vote_explore.like"
ACTION_VOTE_EXPLORE_COMMENT = "vote_explore.comment"
ACTION_VOTE_EXPLORE_SUBMIT = "vote_explore.submit"
ACTION_ENTRY_CREATE = "knowledge_entry.create"
ACTION_ENTRY_UPDATE = "knowledge_entry.update"
ACTION_ENTRY_DELETE = "knowledge_entry.delete"
ACTION_ENTRY_IMPORT = "knowledge_entry.import"
ACTION_LINK_CREATE = "curated_link.create"
ACTION_LINK_UPDATE = "curated_link.update"
ACTION_LINK_DELETE = "curated_link.delete"
ACTION_TEACHER_REVIEW_CREATE = "teacher_review.create"
ACTION_SOURCE_CREATE = "source.create"
ACTION_SOURCE_UPDATE = "source.update"
ACTION_SOURCE_DELETE = "source.delete"
ACTION_SOURCE_SYNC = "source.sync"
ACTION_TASK_CREATE = "sync_task.create"
ACTION_TASK_UPDATE = "sync_task.update"
ACTION_TASK_DELETE = "sync_task.delete"
ACTION_TASK_RUN = "sync_task.run"
ACTION_SYNC_RETRY = "sync_record.retry"
ACTION_PUBLISH_PREVIEW = "publish.preview"
ACTION_PUBLISH_CONFIRM = "publish.confirm"
ACTION_PUBLISH_RECEIPT = "publish.receipt"
ACTION_PUBLISH_ADMIN_UPDATE = "publish.admin_update"
ACTION_STUDENT_REGISTER = "student.register"
ACTION_STUDENT_COMPLETE_PROFILE = "student.complete_profile"
ACTION_STUDENT_CHANGE_PASSWORD = "student.change_password"
ACTION_STUDENT_RESET_PASSWORD = "student.reset_password"
ACTION_CRAWL_CANDIDATE_CREATE = "crawl.candidate_create"
ACTION_CRAWL_VERIFY = "crawl.verify"
ACTION_CRAWL_START = "crawl.start"
ACTION_CRAWL_CANCEL = "crawl.cancel"
ACTION_CRAWL_PUBLISH = "crawl.publish"
ACTION_STUDENT_VOTE_HASH_SET = "student.vote_hash_set"
ACTION_STUDENT_VOTE_HASH_CLEAR = "student.vote_hash_clear"
ACTION_STUDENT_VOTE_HASH_VIEW = "student.vote_hash_view"
ACTION_ADMISSION_PULL_START = "admissions.pull.start"
ACTION_ADMISSION_PULL_FINISH = "admissions.pull.finish"
ACTION_MENTOR_IMPORT = "mentor.import"
ACTION_MENTOR_IMPORT_OFFLINE = "mentor.import_offline"
ACTION_PRIVATE_REVIEW_LINK_IMPORT = "private_review_link.import"
ACTION_PRIVATE_REVIEW_LINK_BATCH_OFFLINE = "private_review_link.batch_offline"
ACTION_CURATED_RECLASSIFY = "curated_link.reclassify"
ACTION_FEEDBACK_CREATE = "feedback.create"
ACTION_FEEDBACK_UPDATE = "feedback.update"
ACTION_ABOUT_UPDATE = "about.update"
ACTION_ABOUT_ASSET_UPLOAD = "about.asset_upload"
ACTION_ABOUT_ASSET_DELETE = "about.asset_delete"
# 导师公开信息同步（全部走 sanitize_detail，不记录密钥/联系方式原文/页面全文）
ACTION_MENTOR_SYNC_JOB_START = "mentor_sync.job_start"
ACTION_MENTOR_SYNC_JOB_PAUSE = "mentor_sync.job_pause"
ACTION_MENTOR_SYNC_JOB_RESUME = "mentor_sync.job_resume"
ACTION_MENTOR_SYNC_JOB_CANCEL = "mentor_sync.job_cancel"
ACTION_MENTOR_SYNC_JOB_RETRY = "mentor_sync.job_retry"
ACTION_MENTOR_SYNC_JOB_FINISH = "mentor_sync.job_finish"
ACTION_MENTOR_SYNC_CANDIDATE_EDIT = "mentor_sync.candidate_edit"
ACTION_MENTOR_SYNC_CANDIDATE_CONFIRM = "mentor_sync.candidate_confirm"
ACTION_MENTOR_SYNC_CANDIDATE_IGNORE = "mentor_sync.candidate_ignore"
ACTION_MENTOR_SYNC_DATASET_EXPORT = "mentor_sync.dataset_export"
ACTION_MENTOR_SYNC_DATASET_IMPORT = "mentor_sync.dataset_import"
ACTION_MENTOR_SYNC_LLM_DEGRADED = "mentor_sync.llm_degraded"
ACTION_EXPERIENCE_SYNC_START = "experience_sync.start"
ACTION_EXPERIENCE_SYNC_FINISH = "experience_sync.finish"
ACTION_EXPERIENCE_LINK_CREATE = "experience_link.create"
ACTION_EXPERIENCE_LINK_UPDATE = "experience_link.update"
ACTION_EXPERIENCE_LINK_DELETE = "experience_link.delete"

# 敏感键名匹配（归一化后子串匹配），覆盖密码/令牌/Cookie/联系方式等变体
_BLOCKED_DETAIL_KEY_RE = re.compile(
    r"(password|passwd|pwd|secret|token|cookie|authorization|apikey|credential|session|contact|phone|email|wechat|weixin|qq|mobile|hash)",
    re.IGNORECASE,
)
_MAX_DETAIL_DEPTH = 5
_MAX_DETAIL_STRING = 2000


def _is_blocked_key(key: str) -> bool:
    """归一化键名后判断是否属于禁止写入审计 detail 的敏感键。"""

    normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
    # `secret_keys` 仅记录涉及的配置键名清单（不含任何值），允许进入审计元数据
    if normalized == "secretkeys":
        return False
    return _is_secret_key(key) or bool(_BLOCKED_DETAIL_KEY_RE.search(normalized))


def sanitize_detail(detail: dict[str, Any] | None) -> dict[str, Any]:
    """过滤敏感键并对字符串值做脱敏，保证审计 detail 可安全保存与回显。"""

    if not detail:
        return {}

    def _clean(value: Any, depth: int = 0) -> Any:
        if depth > _MAX_DETAIL_DEPTH:
            return None
        if isinstance(value, dict):
            return {
                str(k): _clean(v, depth + 1)
                for k, v in value.items()
                if not _is_blocked_key(str(k))
            }
        if isinstance(value, list):
            return [_clean(item, depth + 1) for item in value[:200]]
        if isinstance(value, str):
            cleaned = contact_service.mask_text(redact_sensitive(value) or "") or ""
            return cleaned[:_MAX_DETAIL_STRING]
        return value

    return _clean(detail)


def write_audit(
    db: Session,
    action: str,
    actor_type: str = "system",
    actor_id: str | None = None,
    actor_username: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """创建一条审计日志对象并加入当前事务（调用方负责 commit）。

    参数：`action` 使用本模块动作常量；`actor_*` 记录操作者类型/ID/用户名；`detail` 会被脱敏白名单过滤。
    """

    log = AuditLog(
        actor_type=actor_type,
        actor_id=actor_id,
        actor_username=actor_username,
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=sanitize_detail(detail),
    )
    db.add(log)
    return log


def serialize_audit(log: AuditLog) -> dict[str, Any]:
    """将审计日志 ORM 对象转换为接口响应字典（时间 ISO 字符串）。"""

    return {
        "id": log.id,
        "actor_type": log.actor_type,
        "actor_id": log.actor_id,
        "actor_username": log.actor_username,
        "action": log.action,
        "target_type": log.target_type,
        "target_id": log.target_id,
        "detail": sanitize_detail(log.detail or {}),
        "created_at": log.created_at.isoformat() if log.created_at else None,
    }
