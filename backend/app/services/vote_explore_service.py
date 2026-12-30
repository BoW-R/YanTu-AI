"""vote 站点 `/explore` 接入服务：服务端代登录、会话内存管理、列表归一化与操作代理。

安全边界：
- 用户 Hash 仅用于一次上游登录请求，不落库、不写日志、不进响应；
- 上游会话 Cookie 仅保存在当前进程内存（按用户隔离、带 TTL 与容量上限），不返回浏览器、不落库；
- `VOTE_EXPLORE_BASE_URL` 仅允许管理员配置的 HTTPS 站点源，不接受前端传入 URL；固定上游路径；
- 上游响应按白名单归一化，未知字段丢弃；所有错误映射为统一中文错误码，不透传上游原始响应体。
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.core.errors import AppError
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.vote_explore")

PROBED_AT = "2026-12-18"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_SESSIONS = 1000
_HASH_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{1,128}$")
# 上游注册成功响应字段白名单（仅当响应未直接下发会话 Cookie 时尝试）：
# 只接受明确已知的字段名，未命中或不符合 Hash 格式时 fail-closed，不猜测其他字段。
_REGISTER_HASH_FIELDS = ("hash",)

SORT_OPTIONS: list[dict[str, str]] = [
    {"value": "time", "label": "最新"},
    {"value": "likes", "label": "最多点赞"},
    {"value": "oq", "label": "OQ 比例"},
    {"value": "ok", "label": "刚好比例"},
    {"value": "no", "label": "不行比例"},
]
SORT_VALUES = {item["value"] for item in SORT_OPTIONS}
VOTE_OPTIONS = ["OQ", "刚好", "不行"]
COMMENT_OPTIONS: dict[str, list[str]] = {
    "stance": ["支持", "反对"],
    "school": ["清北", "华五", "C9", "中九", "末九", "211", "双非", "四非"],
    "advisor": ["好导", "羊导", "坑导"],
    "direction": ["主流方向", "match方向", "任意方向", "横向"],
    "preparation": ["提前进组", "准备机试", "任意"],
    "degree": ["保研", "直博", "联培", "任意"],
}

# 投稿表单下拉选项：与 vote.axi404.top/submit 页面当前提供的选项保持一致。
_SUBMISSION_SCHOOL_TIERS = ["清北", "华五", "C9", "中九", "末九", "211", "双非", "四非"]
SUBMISSION_OPTIONS: dict[str, list[str]] = {
    "schoolTier": _SUBMISSION_SCHOOL_TIERS,
    "englishType": ["无", "六级", "雅思", "托福"],
    "awardCategory": ["XCPC", "RM/RC/CTF", "其他"],
    "awardScope": ["国际", "国家", "省级"],
    "awardRank": ["一等奖", "二等奖", "三等奖"],
    "conferenceTier": ["顶会", "CCF-A", "CCF-B", "CCF-C", "CCF-None"],
    "researchResult": ["Poster", "Spotlight", "Oral", "BestPaperCandidate", "BestPaper", "在投"],
    "authorPosition": ["独一", "学生一作", "共一", "二作", "三作及以后"],
    "targetTier": _SUBMISSION_SCHOOL_TIERS,
    "targetAdvisor": ["任意", "羊导", "好导"],
    "targetDegree": ["随意", "硕士", "直博"],
}


@dataclass
class VoteSession:
    """单个用户的 vote 站点内存会话（Cookie 不序列化、不记录日志）。"""

    cookies: dict[str, str]
    expires_at: datetime
    created_at: datetime
    source: str = "login"
    last_sync_at: datetime | None = None
    last_list_total: int | None = None


@dataclass
class _ListCacheEntry:
    expires_monotonic: float
    fetched_at: str
    items: list[dict[str, Any]] = field(default_factory=list)


_sessions: dict[str, VoteSession] = {}
_cache: dict[tuple[str, str], _ListCacheEntry] = {}
_lock = threading.Lock()
# 测试可注入 MockTransport；生产为 None（使用真实 HTTPS 传输）
_transport: httpx.BaseTransport | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _settings():
    return get_effective_settings()


def _base_url(settings) -> str:
    return (settings.vote_explore_base_url or "").strip().rstrip("/")


def _require_enabled(settings) -> str:
    base = _base_url(settings)
    if not settings.vote_explore_enabled or not base.startswith("https://"):
        raise AppError(503, "vote_explore_disabled", "保研定位当前暂未开放，请稍后重试。")
    return base


def _new_client(settings, cookies: dict[str, str] | None = None) -> httpx.Client:
    client = httpx.Client(
        timeout=settings.vote_explore_timeout_seconds,
        follow_redirects=False,
        verify=True,
        transport=_transport,
    )
    if cookies:
        client.cookies.update(cookies)
    return client


def _network_error(exc: Exception) -> AppError:
    if isinstance(exc, httpx.TimeoutException):
        return AppError(504, "vote_upstream_timeout", "目标站点响应超时，请稍后重试")
    return AppError(502, "vote_upstream_error", "目标站点暂时不可用，请稍后重试")


def _check_status(status_code: int, *, login: bool = False, not_found_code: str | None = None) -> None:
    if status_code in (401, 403):
        if login:
            raise AppError(401, "vote_hash_invalid", "Hash 无效或不存在")
        raise AppError(401, "vote_session_expired", "站点会话已过期，请重新输入 Hash")
    if status_code in (400, 404):
        if login:
            raise AppError(401, "vote_hash_invalid", "Hash 无效或不存在")
        if not_found_code:
            raise AppError(404, not_found_code, "未找到对应投稿")
        raise AppError(502, "vote_upstream_error", "目标站点暂时不可用，请稍后重试")
    if status_code == 429:
        raise AppError(429, "vote_rate_limited", "目标站点请求过于频繁，请稍后再试")
    if 300 <= status_code < 400:
        raise AppError(502, "vote_upstream_error", "目标站点返回异常重定向，已中止请求")
    if status_code >= 400:
        raise AppError(502, "vote_upstream_error", "目标站点暂时不可用，请稍后重试")


def _check_register_status(status_code: int) -> None:
    """映射上游注册状态码：避免把 4xx 的注册失败误报为 Hash 无效或学生登录失效。"""

    if 200 <= status_code < 300:
        return
    if status_code == 429:
        raise AppError(429, "vote_rate_limited", "目标站点请求过于频繁，请稍后再试")
    if 300 <= status_code < 400:
        raise AppError(502, "vote_upstream_error", "目标站点返回异常重定向，已中止请求")
    if status_code in (400, 401, 403, 404, 409, 422):
        raise AppError(409, "vote_register_failed", "站点注册失败，请稍后重试或使用已有 Hash 登录")
    raise AppError(502, "vote_upstream_error", "目标站点暂时不可用，请稍后重试")


def _parse_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise AppError(502, "vote_upstream_error", "目标站点返回内容无法解析") from exc


def _ensure_size(response: httpx.Response) -> None:
    length = response.headers.get("content-length")
    if length:
        try:
            if int(length) > MAX_RESPONSE_BYTES:
                raise AppError(502, "vote_upstream_response_too_large", "目标站点响应过大")
        except ValueError:
            pass
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise AppError(502, "vote_upstream_response_too_large", "目标站点响应过大")


def _safe_str(value: Any, max_length: int = 2000) -> str:
    if not isinstance(value, str):
        return ""
    return value[:max_length]


def _safe_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return 0


def _normalize_awards(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return [
        {
            "category": _safe_str(item.get("category"), 200),
            "name": _safe_str(item.get("name"), 300),
            "scope": _safe_str(item.get("scope"), 200),
            "rank": _safe_str(item.get("rank"), 200),
        }
        for item in value[:100]
        if isinstance(item, dict)
    ]


def _normalize_research(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    output: list[dict[str, Any]] = []
    for item in value[:100]:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "conferenceName": _safe_str(item.get("conferenceName"), 300),
            "conferenceTier": _safe_str(item.get("conferenceTier"), 200),
            "result": _safe_str(item.get("result"), 200),
            "authorPosition": _safe_str(item.get("authorPosition"), 200),
            "direction": _safe_str(item.get("direction"), 300),
        }
        if isinstance(item.get("title"), str):
            entry["title"] = _safe_str(item.get("title"), 500)
        if isinstance(item.get("description"), str):
            entry["description"] = _safe_str(item.get("description"), 2000)
        output.append(entry)
    return output


def _normalize_votes(value: Any) -> dict[str, int]:
    source = value if isinstance(value, dict) else {}
    return {
        "OQ": _safe_int(source.get("OQ")),
        "刚好": _safe_int(source.get("刚好")),
        "不行": _safe_int(source.get("不行")),
        "total": _safe_int(source.get("total")),
    }


_OTHER_INFO_KEYS = {
    "research",
    "other",
    "note",
    "notes",
    "remark",
    "awards",
    "competitions",
    "internships",
    "projects",
}

_SECTION_OTHER_INFO_KEYS = ("school", "rank", "awards", "research", "intention")
_SECTION_OTHER_INFO_PER_SECTION_MAX = 20
_SECTION_OTHER_INFO_TOTAL_MAX = 50


def _empty_section_other_info() -> dict[str, list[dict[str, str]]]:
    return {key: [] for key in _SECTION_OTHER_INFO_KEYS}


def _normalize_section_other_info(raw: Any) -> dict[str, list[dict[str, str]]]:
    """按五分区白名单归一化上游其他信息条目，异常结构与未知键直接忽略。"""

    normalized = _empty_section_other_info()
    if not isinstance(raw, dict):
        return normalized
    total = 0
    for key in _SECTION_OTHER_INFO_KEYS:
        value = raw.get(key)
        if not isinstance(value, list):
            continue
        entries: list[dict[str, str]] = []
        for item in value[:_SECTION_OTHER_INFO_PER_SECTION_MAX]:
            if total >= _SECTION_OTHER_INFO_TOTAL_MAX:
                break
            if not isinstance(item, dict):
                continue
            label = _safe_str(item.get("label"), 100).strip()
            content = _safe_str(item.get("content"), 2000).strip()
            if not content:
                continue
            entries.append({"label": label, "content": content})
            total += 1
        normalized[key] = entries
    return normalized

# 目标院校信息白名单与解析上限：上游可能以对象、JSON 文本、普通文本或数组返回。
_TARGET_SCHOOL_FIELD_LIMITS: dict[str, int] = {
    "tier": 100,
    "advisor": 200,
    "direction": 300,
    "degree": 100,
    "name": 300,
}
_TARGET_SCHOOL_PARSE_LIMIT = 5000
_TARGET_SCHOOL_NAME_LIMIT = 300
_TARGET_SCHOOL_LIST_MAX = 100


@dataclass
class _TargetSchoolSource:
    """单个目标院校来源的解析结果（仅含白名单字段/纯文本/非法标记）。"""

    fields: dict[str, str]
    has_structured: bool = False
    plain_text: str = ""
    names: list[str] = field(default_factory=list)
    invalid: bool = False


def _empty_target_school_fields() -> dict[str, str]:
    return {key: "" for key in _TARGET_SCHOOL_FIELD_LIMITS}


def _extract_target_school_fields(value: dict[str, Any]) -> dict[str, str]:
    """按白名单提取目标院校字段，未知键与非字符串值丢弃。"""

    return {
        key: _safe_str(value.get(key), limit).strip()
        for key, limit in _TARGET_SCHOOL_FIELD_LIMITS.items()
    }


def _has_target_school_fields(fields: dict[str, str]) -> bool:
    return any(fields.get(key) for key in _TARGET_SCHOOL_FIELD_LIMITS)


def _collect_target_school_names(value: Any) -> list[str]:
    """从数组形态中仅收集学校名称：字符串元素或对象元素的 name 白名单字段。"""

    if not isinstance(value, list):
        return []
    names: list[str] = []
    for entry in value[:_TARGET_SCHOOL_LIST_MAX]:
        if isinstance(entry, str):
            name = _safe_str(entry, _TARGET_SCHOOL_NAME_LIMIT).strip()
        elif isinstance(entry, dict):
            name = _safe_str(entry.get("name"), _TARGET_SCHOOL_NAME_LIMIT).strip()
        else:
            continue
        if name:
            names.append(name)
    return names


def _parse_target_school_source(value: Any) -> _TargetSchoolSource:
    """兼容对象、JSON 文本、普通文本与数组形态；非法 JSON 样式只标记 invalid，不保留原文。"""

    empty = _empty_target_school_fields()
    if isinstance(value, dict):
        fields = _extract_target_school_fields(value)
        return _TargetSchoolSource(fields=fields, has_structured=_has_target_school_fields(fields))
    if isinstance(value, list):
        names = _collect_target_school_names(value)
        fields = _empty_target_school_fields()
        if names:
            fields["name"] = _safe_str("、".join(names), _TARGET_SCHOOL_NAME_LIMIT).strip()
        return _TargetSchoolSource(fields=fields, has_structured=bool(names), names=names)
    if not isinstance(value, str):
        return _TargetSchoolSource(fields=empty)
    text = _safe_str(value, _TARGET_SCHOOL_PARSE_LIMIT).strip()
    if not text:
        return _TargetSchoolSource(fields=empty)
    if text[0] in "{[":
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            return _TargetSchoolSource(fields=empty, invalid=True)
        if isinstance(parsed, dict):
            fields = _extract_target_school_fields(parsed)
            return _TargetSchoolSource(fields=fields, has_structured=_has_target_school_fields(fields))
        if isinstance(parsed, list):
            names = _collect_target_school_names(parsed)
            fields = _empty_target_school_fields()
            if names:
                fields["name"] = _safe_str("、".join(names), _TARGET_SCHOOL_NAME_LIMIT).strip()
            return _TargetSchoolSource(fields=fields, has_structured=bool(names), names=names)
        return _TargetSchoolSource(fields=empty, invalid=True)
    return _TargetSchoolSource(fields=empty, plain_text=text)


def _normalize_target_school(
    target_school_raw: Any,
    target_schools_raw: Any,
) -> tuple[dict[str, str], str, str]:
    """归一化目标院校信息：输出五键对象、纯文本名称与状态，绝不透传 JSON 原文。"""

    try:
        school_source = _parse_target_school_source(target_school_raw)
        schools_source = _parse_target_school_source(target_schools_raw)
    except Exception:  # noqa: BLE001 - 单条投稿解析异常不得影响整批列表/详情
        return _empty_target_school_fields(), "", "invalid"

    fields = _empty_target_school_fields()
    for key in _TARGET_SCHOOL_FIELD_LIMITS:
        fields[key] = school_source.fields.get(key) or schools_source.fields.get(key) or ""

    if schools_source.has_structured:
        if schools_source.names:
            schools_text = _safe_str("、".join(schools_source.names), _TARGET_SCHOOL_PARSE_LIMIT).strip()
        else:
            schools_text = _safe_str(schools_source.fields.get("name", ""), _TARGET_SCHOOL_PARSE_LIMIT).strip()
    elif schools_source.plain_text:
        schools_text = _safe_str(schools_source.plain_text, _TARGET_SCHOOL_PARSE_LIMIT)
    elif school_source.plain_text:
        schools_text = _safe_str(school_source.plain_text, _TARGET_SCHOOL_PARSE_LIMIT)
    else:
        schools_text = ""

    if school_source.has_structured or schools_source.has_structured:
        status = "structured"
    elif schools_source.plain_text or school_source.plain_text:
        status = "text"
    elif school_source.invalid or schools_source.invalid:
        status = "invalid"
    else:
        status = "empty"
    return fields, schools_text, status


def _normalize_submission(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise AppError(502, "vote_upstream_error", "目标站点返回的投稿数据格式异常")
    raw_id = item.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
        raise AppError(502, "vote_upstream_error", "目标站点返回的投稿编号异常")
    other_info_raw = item.get("otherInfo")
    other_info: dict[str, str] = {}
    if isinstance(other_info_raw, dict):
        for key, value in list(other_info_raw.items())[:50]:
            if isinstance(key, str) and key in _OTHER_INFO_KEYS and isinstance(value, str):
                other_info[key] = _safe_str(value, 2000)
    section_raw = item.get("sectionOtherInfo")
    if not isinstance(section_raw, dict) and isinstance(other_info_raw, dict):
        # 兼容上游把五分区数组直接放在 otherInfo 下的形态，仅取五分区键数组。
        section_raw = {
            key: other_info_raw.get(key)
            for key in _SECTION_OTHER_INFO_KEYS
            if isinstance(other_info_raw.get(key), list)
        }
    section_other_info = _normalize_section_other_info(section_raw)
    target_school, target_schools, target_school_status = _normalize_target_school(
        item.get("targetSchool"),
        item.get("targetSchools"),
    )
    my_vote_raw = item.get("myVote")
    my_vote = my_vote_raw if isinstance(my_vote_raw, str) and my_vote_raw in VOTE_OPTIONS else None
    normalized: dict[str, Any] = {
        "id": raw_id,
        "schoolTier": _safe_str(item.get("schoolTier"), 200),
        "schoolName": _safe_str(item.get("schoolName"), 300),
        "englishType": _safe_str(item.get("englishType"), 100),
        "englishScore": _safe_int(item.get("englishScore")),
        "rank": _safe_int(item.get("rank")),
        "totalStudents": _safe_int(item.get("totalStudents")),
        "awards": _normalize_awards(item.get("awards")),
        "research": _normalize_research(item.get("research")),
        "otherInfo": other_info,
        "sectionOtherInfo": section_other_info,
        "targetSchools": target_schools,
        "createdAt": _safe_str(item.get("createdAt"), 100),
        "editedAt": item.get("editedAt") if isinstance(item.get("editedAt"), str) else None,
        "targetSchool": target_school,
        "targetSchoolStatus": target_school_status,
        "votes": _normalize_votes(item.get("votes")),
        "likeCount": _safe_int(item.get("likeCount")),
        "commentCount": _safe_int(item.get("commentCount")),
        "isLiked": bool(item.get("isLiked")) if isinstance(item.get("isLiked"), bool) else False,
        "myVote": my_vote,
    }
    if isinstance(item.get("title"), str):
        normalized["title"] = _safe_str(item.get("title"), 500)
    if isinstance(item.get("description"), str):
        normalized["description"] = _safe_str(item.get("description"), 5000)
    return normalized


def _normalize_comments(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise AppError(502, "vote_upstream_error", "目标站点返回的评论数据格式异常")
    items: list[dict[str, Any]] = []
    for entry in data[:500]:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            continue
        items.append(
            {
                "id": raw_id,
                "content": _safe_str(entry.get("content"), 10000),
                "createdAt": _safe_str(entry.get("createdAt"), 100),
            }
        )
    return items


def _clear_user_cache(user_id: str) -> None:
    with _lock:
        for key in [item for item in _cache if item[0] == user_id]:
            _cache.pop(key, None)


def _drop_session(user_id: str) -> None:
    with _lock:
        _sessions.pop(user_id, None)


def open_upstream_client(settings, cookies: dict[str, str] | None = None) -> httpx.Client:
    """公共封装：创建受控上游 HTTP 客户端（复用现有超时/HTTPS/禁止重定向与测试传输层）。"""

    return _new_client(settings, cookies)


def require_base_url(settings) -> str:
    """公共封装：校验保研定位接入已启用且基地址为 HTTPS 源地址。"""

    return _require_enabled(settings)


def session_cookies_or_error(user_id: str, settings) -> dict[str, str]:
    """公共封装：读取当前学生有效站点会话 Cookie，缺失/过期给出中文业务错误。"""

    return _session_cookies_or_error(user_id, settings)


def ensure_response_size(response: httpx.Response) -> None:
    """公共封装：限制上游响应体大小。"""

    _ensure_size(response)


def parse_json_response(response: httpx.Response) -> Any:
    """公共封装：解析上游 JSON 响应，不泄露原始响应体。"""

    return _parse_json(response)


def clear_user_cache(user_id: str) -> None:
    """公共封装：清理当前用户的站点列表缓存。"""

    _clear_user_cache(user_id)


def drop_user_session(user_id: str) -> None:
    """公共封装：清理当前用户的内存站点会话（上游返回 401/403 时使用）。"""

    _drop_session(user_id)


def reset_vote_explore_state() -> None:
    """清空内存会话与列表缓存（仅测试/运维重置使用）。"""

    with _lock:
        _sessions.clear()
        _cache.clear()


def _transfer_notice(base: str) -> str:
    """转接模式的说明。"""

    target = f"{base}/explore" if base else "目标站点地址"
    return f"定位总览当前以页内转接方式打开目标网页 {target}；如无法加载，请在新标签打开或复制站点地址。"


def meta(settings=None) -> dict[str, Any]:
    """公开前端元数据：不含任何凭证与会话信息，不发起外部网络请求。

    保研定位默认使用平台页内模式（`mode="in_platform"`）：前端在同源页面内复用会话、注册、
    列表与互动代理接口完成站点账号接入和内容浏览。为兼容旧调用方保留 `transfer_only`（固定为
    false）与 `transfer`（固定为 null）字段，且不返回 Hash、Cookie 或上游响应体。
    """

    settings = settings or _settings()
    base = _base_url(settings)
    explore_url = f"{base}/explore" if base else ""
    enabled = bool(settings.vote_explore_enabled and base.startswith("https://"))
    notice = (
        "在保研定位页内登录或注册站点账号后查看投稿列表并参与互动。"
    ) if enabled else (
        "保研定位当前暂未开放，请稍后重试。"
    )
    from app.services import vote_submission_service

    return {
        "enabled": enabled,
        "site_url": base,
        "explore_url": explore_url,
        "probed_at": PROBED_AT,
        "sort_options": SORT_OPTIONS,
        "vote_options": VOTE_OPTIONS,
        "comment_options": COMMENT_OPTIONS,
        "submission_options": SUBMISSION_OPTIONS,
        "notice": notice,
        "mode": "in_platform",
        "transfer_only": False,
        "transfer": None,
        "submit": vote_submission_service.submit_create_availability(settings),
    }


def _store_session(user_id: str, cookies: dict[str, str], source: str, settings) -> VoteSession:
    """把上游会话 Cookie 写入进程内存（按用户隔离、TTL、容量淘汰并清理列表缓存）。"""

    now = _utcnow()
    session = VoteSession(
        cookies=cookies,
        expires_at=now + timedelta(minutes=settings.vote_explore_session_ttl_minutes),
        created_at=now,
        source=source,
    )
    with _lock:
        if len(_sessions) >= MAX_SESSIONS and user_id not in _sessions:
            oldest_key = min(_sessions, key=lambda key: _sessions[key].created_at)
            _sessions.pop(oldest_key, None)
        _sessions[user_id] = session
        for key in [item for item in _cache if item[0] == user_id]:
            _cache.pop(key, None)
    return session


def _upstream_login(settings, base: str, candidate: str) -> dict[str, str]:
    """向上游提交一次 Hash 登录并提取响应 Cookie；Hash/Cookie 不记录、不回显。"""

    try:
        with _new_client(settings) as client:
            response = client.post(f"{base}/api/auth/login", json={"hash": candidate})
            _ensure_size(response)
            _check_status(response.status_code, login=True)
            return {cookie.name: cookie.value for cookie in client.cookies.jar}
    except AppError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise _network_error(exc) from exc


def login(user_id: str, hash_value: str, settings=None) -> dict[str, Any]:
    """使用用户提交的 Hash 完成上游登录，仅将上游 Cookie 存入服务端内存会话。"""

    settings = settings or _settings()
    base = _require_enabled(settings)
    candidate = (hash_value or "").strip()
    if not candidate or not _HASH_RE.fullmatch(candidate):
        raise AppError(422, "validation_error", "请输入有效的 Hash")
    cookies = _upstream_login(settings, base, candidate)
    if not cookies:
        raise AppError(502, "vote_upstream_error", "目标站点登录响应异常，请稍后重试")
    session = _store_session(user_id, cookies, "login", settings)
    # 不保留 hash、Cookie 或上游响应体的引用
    del candidate
    return {"authenticated": True, "expires_at": session.expires_at.isoformat()}


def login_with_saved_hash(user_id: str, db=None, settings=None) -> dict[str, Any]:
    """使用当前学生账号已加密绑定的 Hash 完成上游登录；请求/响应/日志均不携带 Hash 明文。"""

    settings = settings or _settings()
    base = _require_enabled(settings)
    from app.services import vote_hash_service

    info = vote_hash_service.hash_status(db, user_id)
    status = info.get("saved_hash_status")
    if status == "none":
        raise AppError(409, "vote_saved_hash_missing", "当前账号未保存站点 Hash，请使用其他 Hash 登录或一键注册")
    saved_hash = info.get("saved_hash")
    if status != "saved" or not vote_hash_service.is_valid_hash(saved_hash):
        raise AppError(
            409,
            "vote_saved_hash_unavailable",
            "已保存的 Hash 当前不可用，请联系管理员重新设置或使用其他 Hash 登录",
        )
    try:
        cookies = _upstream_login(settings, base, saved_hash)
    except AppError as exc:
        if exc.code == "vote_hash_invalid":
            # 保留账号绑定不清除，仅提示重新绑定或改用其他 Hash 登录
            raise AppError(401, "vote_hash_invalid", "已保存的 Hash 已失效，请重新绑定或使用其他 Hash 登录") from exc
        raise
    finally:
        del saved_hash
    if not cookies:
        raise AppError(502, "vote_upstream_error", "目标站点登录响应异常，请稍后重试")
    session = _store_session(user_id, cookies, "login", settings)
    return {"authenticated": True, "expires_at": session.expires_at.isoformat()}


def _extract_register_hash(payload: Any, cookies: dict[str, str]) -> str | None:
    """从注册响应白名单字段或格式合法的 user_hash Cookie 提取可保存 Hash；不猜测其他字段。"""

    if isinstance(payload, dict):
        for field_name in _REGISTER_HASH_FIELDS:
            raw = payload.get(field_name)
            if isinstance(raw, str):
                candidate = raw.strip()
                if candidate and _HASH_RE.fullmatch(candidate):
                    return candidate
    cookie_value = (cookies.get("user_hash") or "").strip()
    if cookie_value and _HASH_RE.fullmatch(cookie_value):
        return cookie_value
    return None


def register(user_id: str, settings=None, db=None) -> dict[str, Any]:
    """新用户注册并领取站点账号：捕获注册 Hash 并加密绑定到学生账号；响应不回显 Hash/Cookie。"""

    settings = settings or _settings()
    base = _require_enabled(settings)
    session_hash: str | None = None
    captured_hash: str | None = None
    cookies: dict[str, str] = {}
    try:
        with _new_client(settings) as client:
            # 与上游公开服务端调用一致：POST 注册接口，不发送请求体或自定义头
            response = client.post(f"{base}/api/auth/register")
            _ensure_size(response)
            _check_register_status(response.status_code)
            payload = _parse_json(response)
            cookies = {cookie.name: cookie.value for cookie in client.cookies.jar}
        captured_hash = _extract_register_hash(payload, cookies)
        if not cookies:
            # 上游未直接下发会话 Cookie 时，仅在响应含白名单字段时于服务端内部换取会话
            if captured_hash:
                session_hash = captured_hash
            del payload
            if not session_hash:
                raise AppError(502, "vote_upstream_error", "目标站点注册响应缺少会话信息")
            cookies = _upstream_login(settings, base, session_hash)
            session_hash = None
            if not cookies:
                raise AppError(502, "vote_upstream_error", "目标站点注册响应缺少会话信息")
    except AppError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise _network_error(exc) from exc
    if db is not None and captured_hash:
        from app.services import vote_hash_service

        try:
            vote_hash_service.save_hash(
                db,
                user_id,
                captured_hash,
                source="register",
                site_base_url=base,
            )
            db.commit()
        except AppError as exc:
            db.rollback()
            raise AppError(503, "vote_hash_save_failed", "服务端加密能力不可用，Hash 未保存") from exc
    session = _store_session(user_id, cookies, "register", settings)
    del captured_hash
    del session_hash
    return {
        "authenticated": True,
        "expires_at": session.expires_at.isoformat(),
        "source": "register",
    }


def account_status(user_id: str, student_username: str = "", settings=None, db=None) -> dict[str, Any]:
    """返回当前学生账号同步快照：仅向账号本人返回已保存 Hash（来源/时间/缺失提示）。"""

    settings = settings or _settings()
    base = _base_url(settings)
    enabled = bool(settings.vote_explore_enabled and base.startswith("https://"))
    now = _utcnow()
    from app.services import vote_hash_service

    hash_info = vote_hash_service.hash_status(db, user_id)
    saved_status = hash_info["saved_hash_status"]
    with _lock:
        session = _sessions.get(user_id)
        if session is not None and session.expires_at <= now:
            _sessions.pop(user_id, None)
            session = None
        if session is None:
            if saved_status == "none":
                saved_status = "none"
            else:
                saved_status = hash_info["saved_hash_status"]
            notice = hash_info["saved_hash_notice"]
            return {
                "enabled": enabled,
                "student_username": student_username or "",
                "authenticated": False,
                "expires_at": None,
                "source": None,
                "created_at": None,
                "last_sync_at": None,
                "last_list_total": None,
                "saved_hash": hash_info["saved_hash"],
                "saved_hash_status": saved_status,
                "saved_hash_source": hash_info["saved_hash_source"],
                "saved_hash_source_label": hash_info["saved_hash_source_label"],
                "saved_hash_saved_at": hash_info["saved_hash_saved_at"],
                "saved_hash_notice": notice,
            }
        if saved_status == "none" and session.source == "register":
            saved_status = "missing"
        notice = hash_info["saved_hash_notice"]
        if saved_status == "missing" and not notice:
            notice = "未从站点注册响应获取到可保存的 Hash，请联系管理员或使用已有 Hash 登录后绑定"
        return {
            "enabled": enabled,
            "student_username": student_username or "",
            "authenticated": True,
            "expires_at": session.expires_at.isoformat(),
            "source": session.source,
            "created_at": session.created_at.isoformat(),
            "last_sync_at": session.last_sync_at.isoformat() if session.last_sync_at else None,
            "last_list_total": session.last_list_total,
            "saved_hash": hash_info["saved_hash"],
            "saved_hash_status": saved_status,
            "saved_hash_source": hash_info["saved_hash_source"],
            "saved_hash_source_label": hash_info["saved_hash_source_label"],
            "saved_hash_saved_at": hash_info["saved_hash_saved_at"],
            "saved_hash_notice": notice,
        }


def _update_sync_metadata(user_id: str, total: int) -> None:
    """在列表拉取成功后更新当前学生会话的非敏感同步摘要。"""

    now = _utcnow()
    with _lock:
        session = _sessions.get(user_id)
        if session is None or session.expires_at <= now:
            return
        session.last_sync_at = now
        session.last_list_total = total


def session_status(user_id: str, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    now = _utcnow()
    with _lock:
        session = _sessions.get(user_id)
        if session is None:
            return {"authenticated": False, "expires_at": None}
        if session.expires_at <= now:
            _sessions.pop(user_id, None)
            return {"authenticated": False, "expires_at": None}
        return {"authenticated": True, "expires_at": session.expires_at.isoformat()}


def logout(user_id: str, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    _drop_session(user_id)
    _clear_user_cache(user_id)
    return {"authenticated": False}


def _session_cookies_or_error(user_id: str, settings) -> dict[str, str]:
    now = _utcnow()
    with _lock:
        session = _sessions.get(user_id)
        if session is None:
            raise AppError(401, "vote_session_required", "请先提交站点 Hash 完成登录")
        if session.expires_at <= now:
            _sessions.pop(user_id, None)
            raise AppError(401, "vote_session_expired", "站点会话已过期，请重新输入 Hash")
        return dict(session.cookies)


def _fetch_list(settings, user_id: str, sort: str, cookies: dict[str, str]) -> tuple[list[dict[str, Any]], str]:
    cache_seconds = int(settings.vote_explore_cache_seconds or 0)
    cache_key = (user_id, sort)
    if cache_seconds > 0:
        now_mono = time.monotonic()
        with _lock:
            entry = _cache.get(cache_key)
            if entry is not None and entry.expires_monotonic > now_mono:
                return copy.deepcopy(entry.items), entry.fetched_at
    base = _require_enabled(settings)
    try:
        with _new_client(settings, cookies) as client:
            response = client.get(f"{base}/api/submissions/all", params={"sort": sort})
            _ensure_size(response)
            if response.status_code in (401, 403):
                _drop_session(user_id)
                raise AppError(401, "vote_session_expired", "站点会话已过期，请重新输入 Hash")
            _check_status(response.status_code)
            data = _parse_json(response)
    except AppError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise _network_error(exc) from exc
    if not isinstance(data, list):
        raise AppError(502, "vote_upstream_error", "目标站点返回的列表格式异常")
    items = [_normalize_submission(item) for item in data]
    fetched_at = _utcnow().isoformat()
    if cache_seconds > 0:
        with _lock:
            _cache[cache_key] = _ListCacheEntry(
                expires_monotonic=time.monotonic() + cache_seconds,
                fetched_at=fetched_at,
                items=copy.deepcopy(items),
            )
    return items, fetched_at


def list_explore(user_id: str, sort: str = "time", settings=None, refresh: bool = False) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if sort not in SORT_VALUES:
        raise AppError(422, "validation_error", "排序参数不合法")
    if refresh:
        _clear_user_cache(user_id)
    cookies = _session_cookies_or_error(user_id, settings)
    items, fetched_at = _fetch_list(settings, user_id, sort, cookies)
    _update_sync_metadata(user_id, len(items))
    return {"items": items, "total": len(items), "sort": sort, "fetched_at": fetched_at}


def _fetch_comments(settings, user_id: str, cookies: dict[str, str], submission_id: int) -> list[dict[str, Any]]:
    base = _require_enabled(settings)
    try:
        with _new_client(settings, cookies) as client:
            response = client.get(f"{base}/api/submissions/{submission_id}/comments")
            _ensure_size(response)
            if response.status_code in (401, 403):
                _drop_session(user_id)
                raise AppError(401, "vote_session_expired", "站点会话已过期，请重新输入 Hash")
            _check_status(response.status_code, not_found_code="vote_submission_not_found")
            data = _parse_json(response)
    except AppError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise _network_error(exc) from exc
    return _normalize_comments(data)


def get_submission_detail(user_id: str, submission_id: int, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if submission_id <= 0:
        raise AppError(422, "validation_error", "投稿编号不合法")
    cookies = _session_cookies_or_error(user_id, settings)
    items, _fetched_at = _fetch_list(settings, user_id, "time", cookies)
    found = next((item for item in items if item["id"] == submission_id), None)
    if found is None:
        raise AppError(404, "vote_submission_not_found", "未找到对应投稿")
    comments = _fetch_comments(settings, user_id, cookies, submission_id)
    return {
        "item": copy.deepcopy(found),
        "comments": comments,
        "comment_total": len(comments),
        "fetched_at": _utcnow().isoformat(),
    }


def _post_operation(
    settings,
    user_id: str,
    cookies: dict[str, str],
    path: str,
    payload: dict[str, Any],
    *,
    not_found_code: str | None = None,
) -> dict[str, Any]:
    base = _require_enabled(settings)
    try:
        with _new_client(settings, cookies) as client:
            response = client.post(f"{base}{path}", json=payload)
            _ensure_size(response)
            if response.status_code in (401, 403):
                _drop_session(user_id)
                raise AppError(401, "vote_session_expired", "站点会话已过期，请重新输入 Hash")
            _check_status(response.status_code, not_found_code=not_found_code)
            data = _parse_json(response)
    except AppError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise _network_error(exc) from exc
    if not isinstance(data, dict):
        raise AppError(502, "vote_upstream_error", "目标站点返回格式异常")
    return data


def vote_submission(user_id: str, submission_id: int, vote: str, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if submission_id <= 0:
        raise AppError(422, "validation_error", "投稿编号不合法")
    if vote not in VOTE_OPTIONS:
        raise AppError(422, "validation_error", "投票选项不合法")
    cookies = _session_cookies_or_error(user_id, settings)
    data = _post_operation(
        settings,
        user_id,
        cookies,
        "/api/votes",
        {"submissionId": submission_id, "vote": vote},
        not_found_code="vote_submission_not_found",
    )
    distribution = data.get("distribution")
    if not isinstance(distribution, dict):
        raise AppError(502, "vote_upstream_error", "目标站点投票响应缺少必要字段")
    normalized_dist: dict[str, int] = {}
    for key in ("OQ", "刚好", "不行", "total"):
        raw = distribution.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise AppError(502, "vote_upstream_error", "目标站点投票响应缺少必要字段")
        normalized_dist[key] = int(raw)
    if "myVote" not in data:
        raise AppError(502, "vote_upstream_error", "目标站点投票响应缺少必要字段")
    my_vote = data.get("myVote")
    if my_vote is not None and (not isinstance(my_vote, str) or my_vote not in VOTE_OPTIONS):
        raise AppError(502, "vote_upstream_error", "目标站点投票响应格式异常")
    _clear_user_cache(user_id)
    return {"distribution": normalized_dist, "myVote": my_vote}


def like_submission(user_id: str, submission_id: int, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if submission_id <= 0:
        raise AppError(422, "validation_error", "投稿编号不合法")
    cookies = _session_cookies_or_error(user_id, settings)
    data = _post_operation(
        settings,
        user_id,
        cookies,
        "/api/likes",
        {"submissionId": submission_id},
        not_found_code="vote_submission_not_found",
    )
    is_liked = data.get("isLiked")
    like_count = data.get("likeCount")
    if not isinstance(is_liked, bool) or isinstance(like_count, bool) or not isinstance(like_count, (int, float)):
        raise AppError(502, "vote_upstream_error", "目标站点点赞响应缺少必要字段")
    _clear_user_cache(user_id)
    return {"isLiked": is_liked, "likeCount": int(like_count)}


def get_comments(user_id: str, submission_id: int, settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if submission_id <= 0:
        raise AppError(422, "validation_error", "投稿编号不合法")
    cookies = _session_cookies_or_error(user_id, settings)
    items = _fetch_comments(settings, user_id, cookies, submission_id)
    return {"items": items, "total": len(items)}


def post_comment(user_id: str, submission_id: int, payload: dict[str, str], settings=None) -> dict[str, Any]:
    settings = settings or _settings()
    _require_enabled(settings)
    if submission_id <= 0:
        raise AppError(422, "validation_error", "投稿编号不合法")
    for field_name, options in COMMENT_OPTIONS.items():
        value = payload.get(field_name)
        if not isinstance(value, str) or value not in options:
            raise AppError(422, "validation_error", f"评论字段 `{field_name}` 取值不合法")
    cookies = _session_cookies_or_error(user_id, settings)
    data = _post_operation(
        settings,
        user_id,
        cookies,
        f"/api/submissions/{submission_id}/comments",
        {key: payload[key] for key in COMMENT_OPTIONS},
        not_found_code="vote_submission_not_found",
    )
    raw_id = data.get("id")
    content = data.get("content")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or not isinstance(content, str):
        raise AppError(502, "vote_upstream_error", "目标站点评论响应缺少必要字段")
    item = {
        "id": raw_id,
        "content": _safe_str(content, 10000),
        "createdAt": _safe_str(data.get("createdAt"), 100),
    }
    _clear_user_cache(user_id)
    return {"item": item}
