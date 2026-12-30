"""保研定位合并页元数据服务（只读运行配置，不发起任何外部请求）。

仅聚合 `vote_site_url` 与 `vote_explore_base_url` 供旧调用方与冒烟兼容；默认运行时为平台
页内模式，不内嵌目标站点网页，也不返回任何凭证、Cookie 或站点 Hash。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.services.runtime_config_service import get_effective_settings as get_settings

HUB_NOTICE = "在保研定位页内登录或注册站点账号后查看定位投稿列表、投票、点赞与评论互动。"
HUB_DEGRADED_NOTICE = "目标站点暂时不可达或响应异常时，页面将给出中文提示并支持重试。"
HUB_DISABLED_NOTICE = "保研定位当前暂未开放，请稍后重试。"


def _safe_http_url(value: str | None) -> str | None:
    """仅接受 http/https 绝对地址；非法或为空时返回 None。"""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return text


def _join_explore(base_url: str) -> str | None:
    """在站点基地址后拼接 /explore（去掉基地址尾部斜杠）。"""

    safe_base = _safe_http_url(base_url)
    if not safe_base:
        return None
    return safe_base.rstrip("/") + "/explore"


def build_hub_meta() -> dict[str, Any]:
    """构造合并页元数据：profile/explore URL、视图列表、提示与兜底动作。"""

    settings = get_settings()
    profile_url = _safe_http_url(getattr(settings, "vote_site_url", ""))
    explore_url = (
        _join_explore(getattr(settings, "vote_explore_base_url", ""))
        if bool(getattr(settings, "vote_explore_enabled", True))
        else None
    )
    views: list[dict[str, str]] = []
    if profile_url:
        views.append({"key": "profile", "label": "登录 / 注册 / 发布", "url": profile_url})
    if explore_url:
        views.append({"key": "explore", "label": "保研定位", "url": explore_url})
    enabled = bool(views)
    return {
        "enabled": enabled,
        "site_url": profile_url,
        "profile_url": profile_url,
        "explore_url": explore_url,
        "default_view": views[0]["key"] if views else None,
        "views": views,
        "mode": "in_platform",
        "transfer_only": False,
        "notice": HUB_NOTICE if enabled else HUB_DISABLED_NOTICE,
        "degraded_notice": HUB_DEGRADED_NOTICE,
        "fallback_actions": ["retry", "open_in_new_tab", "copy_link"],
    }
