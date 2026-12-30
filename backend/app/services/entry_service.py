"""知识库条目与数据源序列化服务：统一公开接口与管理接口的字段、脱敏和降级提示。

安全与最小必要原则：
- 任何接口响应都不返回 `KnowledgeEntry.contact_info` 原文，只返回 `contact_masked` / `contact_hidden` /
  `contact_present` 与说明；公开接口按 `CONTACT_VISIBILITY`（默认 hidden）处理；
- 自由文本字段（summary/content/notes/reputation/extra_fields）输出前再次调用 `mask_text`，防止联系方式通过备注绕过；
- 数据源公开状态不包含凭证配置与内部错误细节；控制台接口也不返回凭证值。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.db.models import KnowledgeEntry, KnowledgeSource
from app.services import contact_service
from app.services.credential_service import safe_public_url
from app.services.credibility import CREDIBILITY_LABELS

# 条目类型与数据源类型的中文标注
ENTRY_TYPE_LABELS: dict[str, str] = {
    "bitable_record": "飞书多维表格记录",
    "document": "飞书云文档",
    "manual": "人工录入条目",
    "baoyanwang_update": "保研网同步更新",
    "policy": "政策条目",
    "university": "院校条目",
    "camp": "招生条目",
    "mentor": "导师条目",
    "suda_policy_link": "苏大政策咨询链接",
    "policy_link": "院校接收推免链接",
    "general_link": "通用链接",
}
SOURCE_TYPE_LABELS: dict[str, str] = {
    "feishu_bitable": "飞书多维表格（历史只读）",
    "feishu_doc": "飞书云文档（历史只读）",
    "baoyanwang": "保研网",
    "daoshipingjia": "导师评价网",
    "manual": "手工数据源",
}
DISPLAY_STATUS_LABELS: dict[str, str] = {
    "visible": "展示中",
    "hidden": "已隐藏",
    "offline": "已下架",
}


def _iso(value: datetime | None) -> str | None:
    """将 datetime 转为 ISO 字符串；None 原样返回。"""

    return value.isoformat() if value else None


def _clean_extra(value: Any, depth: int = 0) -> Any:
    """递归脱敏 extra_fields 中的嵌套字符串与敏感键，保留正常字段结构。"""

    if depth > 5:
        return None
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).startswith("_"):
                continue
            result[str(key)] = _clean_extra(item, depth + 1)
        return result
    if isinstance(value, list):
        return [_clean_extra(item, depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return contact_service.mask_text(value)
    return value


def entry_search_haystack(row: KnowledgeEntry) -> str:
    """构造知识条目公开关键词检索文本（小写），与既有公开接口字段集合保持一致。

    与数据库影子列 `search_haystack` 共用 `app.db.search_normalizer.entry_search_haystack`，
    确保 SQL 下推匹配结果与 Python 过滤逐字符等价。
    """

    from app.db.search_normalizer import entry_search_haystack as _compute

    return _compute(row)


def serialize_entry(
    entry: KnowledgeEntry,
    *,
    public: bool = True,
    settings: Settings | None = None,
    visibility: str | None = None,
) -> dict[str, Any]:
    """序列化知识库条目（公开与管理接口共用）：联系方式永不返回原文。

    列表场景可传入一次解析的 settings/visibility，避免逐行重复读取配置。
    """

    settings = settings or get_settings()
    visibility = visibility or settings.resolved_contact_visibility
    contact = contact_service.public_contact_fields(entry.contact_info, visibility)
    data: dict[str, Any] = {
        "id": entry.id,
        "source_id": entry.source_id,
        "external_id": entry.external_id,
        "entry_type": entry.entry_type,
        "entry_type_label": ENTRY_TYPE_LABELS.get(entry.entry_type, entry.entry_type),
        "title": entry.title,
        "summary": contact_service.mask_text(entry.summary),
        "content": contact_service.mask_text(entry.content),
        "school": entry.school,
        "college": entry.college,
        "teacher": entry.teacher,
        "research_directions": entry.research_directions or [],
        "assessment_result": contact_service.mask_text(entry.assessment_result),
        "notes": contact_service.mask_text(entry.notes),
        "reputation": contact_service.mask_text(entry.reputation),
        "discovery_channel": entry.discovery_channel,
        "extra_fields": _clean_extra(entry.extra_fields if isinstance(entry.extra_fields, dict) else {}),
        "missing_fields": entry.missing_fields or [],
        "source_url": safe_public_url(entry.source_url),
        "source_name": entry.source_name,
        "applicable_year": entry.applicable_year,
        "source_updated_at": entry.source_updated_at,
        "fetched_at": _iso(entry.fetched_at),
        "credibility": entry.credibility,
        "credibility_label": CREDIBILITY_LABELS.get(entry.credibility, "【待核验】"),
        "confidence_note": entry.confidence_note,
        "tags": entry.tags or [],
        "display_status": entry.display_status,
        "display_status_label": DISPLAY_STATUS_LABELS.get(entry.display_status, entry.display_status),
        "created_at": _iso(entry.created_at),
        "updated_at": _iso(entry.updated_at),
        "contact_masked": contact["contact_masked"],
        "contact_hidden": contact["contact_hidden"],
        "contact_present": contact["contact_present"],
        "contact_note": contact["contact_note"],
        "contact_visibility": visibility,
    }
    if not public:
        data["deleted_at"] = _iso(entry.deleted_at)
    return data


# 公开提示中使用的安全错误原因（不暴露内部错误细节与环境变量/配置提示）
PUBLIC_ERROR_REASONS: dict[str, str] = {
    "credential_missing": "访问凭证未配置",
    "permission_denied": "访问权限不足",
    "not_found": "数据源链接或内容不存在",
    "network_error": "网络异常",
    "timeout": "请求超时",
    "rate_limited": "触发访问限频",
    "parse_error": "返回内容解析失败或结构变化",
    "invalid_url": "数据源链接格式无效",
    "login_expired": "登录状态失效",
    "captcha_required": "需要验证码或人工验证",
    "page_structure_changed": "站点页面结构变化",
    "insecure_transport": "明文传输已被禁止，请改用 HTTPS 或人工 Cookie",
}


def source_notice(source: KnowledgeSource, *, public: bool = False) -> str | None:
    """根据数据源最近同步状态生成面向用户/管理员的中文提示（不含内部堆栈或凭证）。

    `public=True` 时仅使用安全错误原因分类，避免向公开页面暴露环境变量名或内部配置指引。
    """

    if source.last_sync_status == "failed":
        if public:
            reason = PUBLIC_ERROR_REASONS.get(source.last_error_code or "", "同步失败")
        else:
            reason = source.last_error_message or source.last_error_code or "未知原因"
        if source.last_success_at:
            return (
                f"数据源「{source.name}」最近一次同步失败：{reason}；"
                f"当前展示 {_iso(source.last_success_at)} 的缓存数据"
            )
        return f"数据源「{source.name}」最近一次同步失败：{reason}；暂无缓存数据"
    if source.last_sync_status == "never" and source.source_type != "manual":
        return f"数据源「{source.name}」尚未同步，暂无缓存数据；请在运营控制台手动触发同步"
    return None


def serialize_source_public(source: KnowledgeSource) -> dict[str, Any]:
    """公开数据源状态：仅返回名称/类型/URL/展示状态/同步时间与提示，不含凭证与内部细节。"""

    return {
        "id": source.id,
        "name": source.name,
        "source_type": source.source_type,
        "source_type_label": SOURCE_TYPE_LABELS.get(source.source_type, source.source_type),
        "url": source.url,
        "display_status": source.display_status,
        "enabled": source.enabled,
        "last_sync_at": _iso(source.last_sync_at),
        "last_success_at": _iso(source.last_success_at),
        "last_sync_status": source.last_sync_status,
        "notice": source_notice(source, public=True),
        "applicable_year": source.applicable_year,
        "default_credibility": source.default_credibility,
    }


def build_knowledge_meta(sources: list[KnowledgeSource]) -> dict[str, Any]:
    """汇总公开知识库 meta：同步状态、陈旧标记 `stale`、最近同步/成功时间与明确提示列表。

    `stale=true` 表示至少一个启用数据源最近同步失败（当前展示的是上次缓存数据）；
    首次同步失败且无缓存时同样返回 `stale=true` 与明确 notice，不静默失败。
    """

    source_payloads = [serialize_source_public(source) for source in sources]
    notices: list[str] = []
    stale = False
    for source, payload in zip(sources, source_payloads):
        if not source.enabled or source.display_status != "visible":
            continue
        if source.last_sync_status == "failed":
            stale = True
        notice = payload.get("notice")
        if notice:
            notices.append(notice)
    sync_times = [source.last_sync_at for source in sources if source.last_sync_at]
    success_times = [source.last_success_at for source in sources if source.last_success_at]
    return {
        "stale": stale,
        "last_sync_at": _iso(max(sync_times)) if sync_times else None,
        "last_success_at": _iso(max(success_times)) if success_times else None,
        "notice": "；".join(notices) if notices else None,
        "notices": notices,
        "sources": source_payloads,
        "contact_visibility": get_settings().resolved_contact_visibility,
    }
