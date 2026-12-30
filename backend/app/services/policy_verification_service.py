"""学院推免政策核验服务：本地优先、官网白名单只读核验、条文对照与失败降级。

约束：
- 本地政策缺失时才发起在线核验；在线核验受 `policy_verify_online_enabled` 开关控制；
- 任何请求（入口页、候选页、robots.txt、重定向目标）仅允许 official_domains.json 白名单主机；
- 遵守 robots.txt、单站点限速 >=1 秒、只读 GET、无登录/Cookie/验证码绕过、最多 3 次重定向、响应体 <=2MB；
- 仅接受内容同时包含推免关键词、目标学校/学院标识与当年/去年年份的官方页面；
- 失败（断网/超时/受限/无入口/PDF 无法解析/年份不明）一律降级为中性缺口，不编造链接或条件；
- 在线核验结果只用于本次响应与进程内 TTL 缓存，不写回 data/knowledge 数据文件；不输出录取概率。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.core.config import Settings
from app.knowledge.models import PolicyItem
from app.knowledge.retrievers import retrieve_college_policies
from app.services.crawl_verification_service import (
    extract_text_from_body,
    load_official_domains,
    normalize_host,
    url_safety_check,
)
from app.services.mentor_sync.targets import host_allowed, official_hosts
from app.services.runtime_config_service import get_effective_settings

_POLICY_KEYWORDS = ("推免", "推荐免试", "免试攻读", "接收推免", "推免生", "预推免")
_LINK_KEYWORDS = ("推免", "推荐免试", "免试攻读", "接收", "实施细则", "工作办法", "招生", "通知", "办法")
_LOGIN_MARKERS = ("请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录")
_CAPTCHA_MARKERS = ("验证码", "人机验证", "滑动验证", "captcha", "geetest", "recaptcha")
_ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}
_MAX_BODY_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 3
_UA = "YanTuAI-PolicyVerify/1.0"
_GAP_NOTES = {
    "missing_college_policy": "暂未收录该学院当年或去年官方推免政策，请打开官方入口核对",
    "disabled": "暂未开启官网核验，暂未收录该学院当年或去年官方推免政策",
    "no_official_entry": "暂未收录该学院官方入口与政策，请打开学院官网核对",
    "network_unavailable": "当前环境无法完成官网核验，暂未收录该学院当年或去年政策",
    "access_blocked": "学院官网需要登录/验证/访问受限，暂无法核验政策",
    "robots_disallowed": "学院官网暂不允许自动核验，暂未收录该学院当年或去年政策",
    "reference_only": "已找到官方文件链接，正文暂无法解析，请打开原文核对",
    "out_of_window": "未找到该学院当年或去年政策，仅找到其他年份资料，请核对官网",
    "year_unknown": "未找到明确标注年份的学院政策，请核对官网",
    "content_mismatch": "未在官网找到与目标学院匹配的当年或去年推免政策，请核对学院官网",
}
_DEFERRED_GAP_NOTE = (
    "本次定位优先核验了其他学院，该学院当年/去年政策暂未完成官网核验"
    "（仅为待核对缺口，不作为负面判断），请打开官方入口核对"
)
_CAPTCHA_LOGIN_STATUS_CODES = {"login_required", "captcha_required", "rate_limited", "access_blocked", "http_401", "http_403"}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_HOST_LAST_REQUEST: dict[str, float] = {}


def clear_policy_verification_cache() -> None:
    """清空进程内政策核验缓存（测试或配置变更时使用）。"""

    with _CACHE_LOCK:
        _CACHE.clear()
        _HOST_LAST_REQUEST.clear()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _normalize(value: Any) -> str:
    return re.sub(r"[\s·\-_（）()]+", "", str(value or "").strip()).lower()


def _safe_http_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if text.startswith(("http://", "https://")) and len(text) <= 500 and " " not in text:
        return text
    return None


def _school_core(school: str) -> str:
    name = str(school or "").strip()
    name = re.sub(r"[（(][^（）()]*[)）]", "", name)
    return name.replace("大学", "").replace("学院", "").strip() or name


def _college_core(college: str | None) -> str:
    text = str(college or "").strip()
    text = re.sub(r"[（(][^（）()]*[)）]", "", text)
    for suffix in ("学院", "学系", "学部", "研究院", "研究中心", "中心", "系"):
        text = text.replace(suffix, "")
    return text.strip()


def policy_entry_urls(
    school: str,
    college: str | None,
    university_data: dict[str, Any] | None,
    settings: Settings,
) -> list[str]:
    """公开的学院官方入口收集包装，供定位队列判断 no_entry 与缓存键。"""

    return _entry_urls(school, college, university_data, settings)


def policy_cache_key(
    school: str,
    college: str | None,
    target_year: int,
    entry_urls: list[str] | None,
) -> str:
    """构造与在线核验缓存一致的内存缓存键（不包含任何密钥）。"""

    return f"{_normalize(school)}|{_normalize(college)}|{int(target_year)}|{'|'.join(entry_urls or [])}"


def get_cached_policy_verification(
    *,
    school: str,
    college: str | None,
    target_year: int,
    university_data: dict[str, Any] | None = None,
    settings: Settings | None = None,
    entry_urls: list[str] | None = None,
) -> dict[str, Any] | None:
    """只读查询进程内政策核验缓存；命中时标记 cached=True，不触发网络也不占在线名额。"""

    settings = settings or get_effective_settings()
    urls = list(entry_urls) if entry_urls is not None else _entry_urls(school, college, university_data, settings)
    key = policy_cache_key(school, college, target_year, urls)
    ttl_seconds = max(1, int(getattr(settings, "policy_verify_cache_ttl_hours", 168) or 168)) * 3600
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and time.time() - cached[0] <= ttl_seconds:
            result = dict(cached[1])
            result["cached"] = True
            return result
    return None


def queued_verification_result(
    *,
    school: str,
    college: str | None,
    target_year: int,
    local: dict[str, Any],
    queue_status: str,
    entry_urls: list[str] | None = None,
) -> dict[str, Any]:
    """构造未排上/预算耗尽时的中性缺口结果（verification_status=queued）。"""

    out_refs = [
        policy_ref_from_wrapped(entry, verification="reference_only", scope_note="超出当年/去年窗口的历史或未来年份资料，不作为当前政策依据")
        for entry in local.get("out_of_window") or []
    ]
    school_refs = [
        policy_ref_from_wrapped(entry, verification="reference_only", scope_note="校级政策/流程参考，不能替代学院接收条件")
        for entry in local.get("school_policies") or []
    ]
    return {
        "school": school,
        "college": college,
        "target_year": target_year,
        "window_years": list(local.get("window_years") or [target_year, target_year - 1]),
        "checked_at": _now_iso(),
        "policies": [],
        "policy_refs": [],
        "school_policies": local.get("school_policies") or [],
        "school_policy_refs": school_refs,
        "out_of_window_refs": out_refs,
        "entry_urls": list(entry_urls or []),
        "source_url": None,
        "evidence_excerpt": None,
        "verification_status": "queued",
        "queue_status": queue_status,
        "reason_code": queue_status,
        "gap_note": _DEFERRED_GAP_NOTE,
        "cached": False,
    }


def apply_validated_soft_matches(
    policy_match: dict[str, Any],
    decisions: list[dict[str, Any]],
) -> dict[str, Any]:
    """把模型校验通过的软条款匹配结果合并进规则结果。

    硬性约束：模型永远不能生成 `unmet`，也不能撤销规则 `unmet`；只有规则 unknown 点位可被
    校验通过的 matched 替换（原文引用必须来自该条文 evidence）。
    """

    result = {
        **policy_match,
        "matched_points": [dict(item) for item in (policy_match.get("matched_points") or [])],
        "unmet_points": [dict(item) for item in (policy_match.get("unmet_points") or [])],
        "unknown_points": [dict(item) for item in (policy_match.get("unknown_points") or [])],
        "soft_points": list(policy_match.get("soft_points") or []),
        "soft_source": str(policy_match.get("soft_source") or "rule"),
    }
    if not decisions:
        return result

    def _norm(value: Any) -> str:
        return _normalize(value)

    applied_any = False
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        outcome = str(decision.get("outcome") or "").strip().lower()
        quote = str(decision.get("evidence_quote") or "").strip()
        if outcome not in {"matched", "unknown"} or len(_norm(quote)) < 4:
            continue
        policy_id = decision.get("policy_id")
        article_no = decision.get("article_no")
        match_index: int | None = None
        for index, point in enumerate(result["unknown_points"]):
            if policy_id is not None and point.get("policy_id") != policy_id:
                continue
            if (article_no or None) != (point.get("article_no") or None) and article_no is not None:
                continue
            evidence_norm = _norm(point.get("evidence"))
            quote_norm = _norm(quote)
            if quote_norm and (quote_norm in evidence_norm or evidence_norm in quote_norm):
                match_index = index
                break
        if match_index is None:
            continue
        point = result["unknown_points"][match_index]
        reason = str(decision.get("reason") or "").strip()[:200]
        soft_entry = {
            **point,
            "outcome": outcome,
            "evidence_quote": quote[:200],
            "reason": reason,
            "source": "llm_validated",
        }
        result["soft_points"].append(soft_entry)
        if outcome == "matched":
            result["unknown_points"].pop(match_index)
            matched = dict(point)
            matched["text"] = f"模型校验匹配：{reason or '条款与个人证据相符'}（原文：{quote[:120]}）"
            matched["source"] = "llm_validated"
            matched["evidence_quote"] = quote[:200]
            result["matched_points"].append(matched)
            applied_any = True
        else:
            # unknown 保持不确定：仅保留原文待核对，不升级也不降级
            point["soft_note"] = reason or "模型核对后仍需按学院原文确认"
        result["soft_source"] = "llm_validated"

    matched = result["matched_points"]
    unknown = result["unknown_points"]
    unmet = result["unmet_points"]
    if unmet:
        status = "unmet"
    elif matched and unknown:
        status = "partial"
    elif matched and not unknown:
        status = "satisfied"
    elif unknown or result.get("has_policy"):
        status = "unknown"
    else:
        status = str(policy_match.get("status") or "unknown")
    result["status"] = status
    result["recommended"] = status != "unmet"
    if applied_any:
        result["soft_source"] = "llm_validated"
    return result


def policy_ref_from_wrapped(
    wrapped: dict[str, Any],
    *,
    verification: str = "local_verified",
    scope_note: str | None = None,
) -> dict[str, Any]:
    """把政策包装条目裁剪为定位响应 `policy_refs` 所需结构（含年份、官方链接与条文）。"""

    data = wrapped.get("data") or {}
    source = wrapped.get("source") or data.get("source") or {}
    clauses = []
    for clause in data.get("clauses") or []:
        if not isinstance(clause, dict) or not str(clause.get("text") or "").strip():
            continue
        clauses.append(
            {
                "topic": clause.get("topic") or "other",
                "text": str(clause.get("text") or "").strip(),
                "article_no": clause.get("article_no"),
            }
        )
    official_url = _safe_http_url(source.get("url"))
    year = data.get("applicable_year") if data.get("applicable_year") is not None else wrapped.get("applicable_year")
    policy_year = data.get("policy_year")
    if scope_note is None:
        scope_note = (
            "学院级推免政策条文（本校学生推荐资格/学院细则，请结合自身是否为目标院校学生判断适用性）"
            if data.get("scope") == "college"
            else "校级推免政策/流程参考，不能替代学院接收条件"
        )
    return {
        "policy_id": wrapped.get("id"),
        "scope": data.get("scope"),
        "school": data.get("school"),
        "college": data.get("college"),
        "notice_kind": data.get("notice_kind"),
        "title": data.get("document_title") or wrapped.get("title"),
        "document_title": data.get("document_title"),
        "policy_year": policy_year,
        "applicable_year": year,
        "official_url": official_url,
        "source_name": source.get("name"),
        "published_at": source.get("published_at"),
        "clauses": clauses,
        "verification": verification,
        "scope_note": scope_note,
        "summary": data.get("summary"),
        "credibility": wrapped.get("credibility"),
    }


def _classify_topic(text: str) -> str:
    if re.search(r"GPA|绩点|平均学分|学分成绩", text, re.I):
        return "gpa"
    if re.search(r"排名|名次|前\s*\d+(?:\.\d+)?\s*%", text):
        return "rank"
    if re.search(r"英语|外语|CET|四级|六级", text, re.I):
        return "english"
    if re.search(r"竞赛|比赛|获奖", text):
        return "competition"
    if re.search(r"科研|论文|专利|学术成果|科研成果", text):
        return "research"
    if re.search(r"综合成绩|综合评价|折算|加权|综合测评", text):
        return "comprehensive_score"
    if re.search(r"材料|提交|申请表|承诺书|报备", text):
        return "materials"
    if re.search(r"\d+\s*月|\d+\s*日|截止|时间|流程|公示|名单", text):
        return "timeline"
    if re.search(r"资格|基本条件|应届|学籍|无违纪|学术不端|本科", text):
        return "eligibility"
    return "other"


def _extract_clauses(text: str, limit: int = 12) -> list[dict[str, Any]]:
    """从页面正文按句切分抽取原文条文，保留逐字摘录与主题归类。"""

    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return []
    sentences = [part.strip() for part in re.split(r"(?<=[。；;！!？?])|\n+", cleaned) if part.strip()]
    keywords = (
        "推免", "免试", "推荐", "GPA", "绩点", "排名", "英语", "外语", "四级", "六级",
        "科研", "论文", "竞赛", "加分", "综合成绩", "资格", "条件", "材料", "报名", "截止",
    )
    clauses: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sentence in sentences:
        if len(sentence) < 8 or len(sentence) > 300:
            continue
        if not any(keyword.lower() in sentence.lower() for keyword in keywords):
            continue
        if sentence in seen:
            continue
        seen.add(sentence)
        clauses.append({"topic": _classify_topic(sentence), "text": sentence, "article_no": None})
        if len(clauses) >= limit:
            break
    return clauses


def _extract_year(title: str, text: str, target_year: int) -> int | None:
    """从标题/正文前段识别适用年份；若明确出现当年/去年返回对应年份，否则返回 None。"""

    haystack = f"{title} {text[:600]}"
    years = [int(value) for value in re.findall(r"(20\d{2})", haystack)]
    if target_year in years:
        return target_year
    if target_year - 1 in years:
        return target_year - 1
    if years:
        return max(years)
    return None


def _infer_notice_kind(title: str) -> str:
    if "接收" in title or "招收" in title:
        return "acceptance"
    if "推荐" in title or "资格" in title:
        return "recommendation"
    return "general"


def _extract_published_at(title: str, text: str) -> str | None:
    match = re.search(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})", f"{title} {text[:800]}")
    if not match:
        return None
    return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"


def _entry_urls(
    school: str,
    college: str | None,
    university_data: dict[str, Any] | None,
    settings: Settings,
) -> list[str]:
    """收集已核验官方入口（学院政策入口/白名单学院站/学校招生入口/已收录学院官网）。"""

    data = university_data or {}
    candidates: list[str] = []
    for entry in data.get("colleges") or []:
        if not isinstance(entry, dict) or not college:
            continue
        if _normalize(entry.get("college")) and (
            _normalize(college) in _normalize(entry.get("college"))
            or _normalize(entry.get("college")) in _normalize(college)
        ):
            url = _safe_http_url(entry.get("policy_url"))
            if url:
                candidates.append(url)
    source_url = _safe_http_url((data.get("source") or {}).get("url"))
    if source_url:
        candidates.append(source_url)
    domains = load_official_domains(settings)
    school_norm = _normalize(school)
    college_norm = _normalize(college)
    for site in domains.get("college_sites") or []:
        if not isinstance(site, dict) or not _safe_http_url(site.get("url")):
            continue
        name_norm = _normalize(site.get("name"))
        if school_norm and school_norm in name_norm and (not college_norm or college_norm in name_norm):
            candidates.append(str(site["url"]).strip())
    try:
        from app.services.mentor_sync.targets import load_catalog

        catalog = load_catalog(settings)
        for school_target in catalog.schools:
            if _normalize(school_target.school) not in {school_norm, _normalize(school)} and school_norm not in _normalize(school_target.school):
                continue
            for college_target in school_target.colleges:
                if college_norm and college_norm not in _normalize(college_target.college) and _normalize(college_target.college) not in college_norm:
                    continue
                url = _safe_http_url(college_target.url)
                if url:
                    candidates.append(url)
    except Exception:  # noqa: BLE001
        pass
    allowed = official_hosts(settings)
    result: list[str] = []
    for url in candidates:
        if url in result or not host_allowed(url, allowed):
            continue
        result.append(url)
    return result[:3]


def _rot_robots_allows(client: httpx.Client, url: str, host: str, timeout: float) -> tuple[bool, str | None]:
    """读取并检查 robots.txt：401/403 视为禁止；超时/不可用跳过并记录原因。"""

    parsed = urlsplit(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        response = client.get(robots_url, timeout=min(timeout, 6.0))
    except httpx.TimeoutException:
        return False, "robots_unavailable"
    except httpx.HTTPError:
        return False, "robots_unavailable"
    if response.status_code in (401, 403):
        return False, "robots_disallowed"
    if response.status_code >= 400:
        return False, "robots_unavailable"
    parser = RobotFileParser()
    parser.set_url(robots_url)
    parser.parse(response.text.splitlines())
    if not parser.can_fetch(_UA, url):
        return False, "robots_disallowed"
    return True, None


def _rate_limit(host: str, min_interval: float = 1.0) -> None:
    now = time.monotonic()
    last = _HOST_LAST_REQUEST.get(host, 0.0)
    wait = min_interval - (now - last)
    if wait > 0:
        time.sleep(min(wait, min_interval))
    _HOST_LAST_REQUEST[host] = time.monotonic()


def _default_fetch(
    url: str,
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
    allowed_hosts: set[str] | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """默认只读抓取：白名单 + URL 安全 + robots + 限速 + 重定向 + 类型/大小/登录验证码检查。"""

    allowed = allowed_hosts if allowed_hosts is not None else official_hosts(settings)
    if not _safe_http_url(url):
        return {"ok": False, "reason_code": "invalid_url", "reason_message": "链接为空或协议非法"}
    if not host_allowed(url, allowed):
        return {"ok": False, "reason_code": "domain_not_whitelisted", "reason_message": "目标主机不在官方域名白名单内"}
    safety = url_safety_check(url)
    if not safety.get("passed"):
        return {"ok": False, "reason_code": str(safety.get("detail") or "unsafe_url"), "reason_message": str(safety.get("reason") or "链接未通过安全检查")}
    timeout = float(getattr(settings, "policy_verify_timeout_seconds", 8.0) or 8.0)
    if timeout_seconds is not None:
        if timeout_seconds <= 0:
            return {"ok": False, "reason_code": "timeout", "reason_message": "单次核验总耗时超出上限", "final_url": url}
        timeout = max(0.1, min(timeout, float(timeout_seconds)))
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    current = str(safety.get("url") or url)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport, headers=headers) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                parsed = urlsplit(current)
                host = normalize_host(parsed.hostname)
                allowed_robots, robots_reason = _rot_robots_allows(client, current, host, timeout)
                if not allowed_robots:
                    return {"ok": False, "reason_code": robots_reason or "robots_disallowed", "reason_message": "robots.txt 禁止或不可用", "final_url": current}
                _rate_limit(host)
                with client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            return {"ok": False, "reason_code": "redirect_error", "reason_message": "重定向缺少位置信息", "final_url": current}
                        target = urljoin(current, location)
                        if not host_allowed(target, allowed):
                            return {"ok": False, "reason_code": "cross_host_redirect", "reason_message": "重定向目标不在官方白名单内", "final_url": target}
                        if not url_safety_check(target).get("passed"):
                            return {"ok": False, "reason_code": "unsafe_url", "reason_message": "重定向目标未通过安全检查", "final_url": target}
                        current = target
                        continue
                    status = response.status_code
                    if status in {401, 403}:
                        return {"ok": False, "reason_code": "access_blocked", "reason_message": "页面需要登录或无权访问", "final_url": current, "status_code": status}
                    if status == 429:
                        return {"ok": False, "reason_code": "rate_limited", "reason_message": "目标站点访问受限", "final_url": current, "status_code": status}
                    if status >= 500:
                        return {"ok": False, "reason_code": "upstream_error", "reason_message": "目标站点服务器错误", "final_url": current, "status_code": status}
                    if not 200 <= status < 300:
                        return {"ok": False, "reason_code": "http_error", "reason_message": f"目标站点返回状态码 {status}", "final_url": current, "status_code": status}
                    content_type = (response.headers.get("content-type") or "").strip()
                    ctype_base = content_type.split(";", 1)[0].strip().lower()
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > _MAX_BODY_BYTES:
                            return {"ok": False, "reason_code": "response_too_large", "reason_message": "页面内容过大", "final_url": current, "status_code": status}
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    if not ctype_base:
                        head = body[:1024].decode("utf-8", errors="ignore").lower()
                        if body[:4] == b"%PDF":
                            ctype_base = "application/pdf"
                        elif "<html" in head or "<!doctype html" in head:
                            ctype_base = "text/html"
                        else:
                            ctype_base = "text/plain"
                    if ctype_base not in _ALLOWED_CONTENT_TYPES:
                        return {"ok": False, "reason_code": "unsupported_content_type", "reason_message": "内容类型不在 HTML/文本/PDF 范围", "final_url": current}
                    title, text = extract_text_from_body(body, ctype_base)
                    haystack = f"{title} {text}".lower()
                    if any(marker.lower() in haystack for marker in _CAPTCHA_MARKERS):
                        return {"ok": False, "reason_code": "captcha_required", "reason_message": "页面要求验证码", "final_url": current}
                    if any(marker.lower() in haystack for marker in _LOGIN_MARKERS) and not any(k in haystack for k in _POLICY_KEYWORDS):
                        return {"ok": False, "reason_code": "login_required", "reason_message": "页面需要登录", "final_url": current}
                    links: list[dict[str, str]] = []
                    if ctype_base != "application/pdf":
                        for match in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', body.decode("utf-8", errors="ignore"), flags=re.I | re.S):
                            href = urljoin(current, match.group(1).strip())
                            label = re.sub(r"<[^>]+>", "", match.group(2))
                            links.append({"url": href, "text": re.sub(r"\s+", " ", label).strip()[:200]})
                    return {
                        "ok": True,
                        "final_url": current,
                        "status_code": status,
                        "content_type": ctype_base,
                        "title": title,
                        "text": text,
                        "links": links,
                    }
            return {"ok": False, "reason_code": "too_many_redirects", "reason_message": "重定向次数过多", "final_url": current}
    except httpx.TimeoutException:
        return {"ok": False, "reason_code": "timeout", "reason_message": "请求超时", "final_url": current}
    except httpx.HTTPError:
        return {"ok": False, "reason_code": "network_error", "reason_message": "无法连接目标页面", "final_url": current}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason_code": "fetch_failed", "reason_message": type(exc).__name__, "final_url": current}


class PolicyVerifier:
    """可注入抓取器/搜索器的政策核验器（离线测试传入 mock）。"""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        fetcher: Any | None = None,
        transport: httpx.BaseTransport | None = None,
        search_provider: Callable[[str, list[str]], list[dict[str, Any]]] | None = None,
        allowed_hosts: set[str] | None = None,
    ) -> None:
        self.settings = settings or get_effective_settings()
        self.fetcher = fetcher
        self.transport = transport
        self.search_provider = search_provider
        self.allowed_hosts = allowed_hosts if allowed_hosts is not None else official_hosts(self.settings)

    deadline: float | None = None

    def fetch(self, url: str) -> dict[str, Any]:
        remaining: float | None = None
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": False, "reason_code": "timeout", "reason_message": "单次核验总耗时超出上限", "final_url": url}
        if self.fetcher is not None:
            result = self.fetcher.fetch(url, kind="policy")
            if isinstance(result, dict):
                return result
            return {
                "ok": bool(getattr(result, "ok", False)),
                "final_url": getattr(result, "final_url", url) or url,
                "status_code": getattr(result, "status_code", None),
                "content_type": getattr(result, "content_type", "") or ("text/html" if getattr(result, "ok", False) else ""),
                "title": getattr(result, "title", "") or "",
                "text": getattr(result, "text", "") or getattr(result, "html", "") or "",
                "links": getattr(result, "links", None) or [],
                "reason_code": getattr(result, "reason_code", None) or "fetch_failed",
                "reason_message": getattr(result, "reason_message", None) or "",
            }
        return _default_fetch(
            url,
            self.settings,
            transport=self.transport,
            allowed_hosts=self.allowed_hosts,
            timeout_seconds=remaining,
        )

    def discover_candidates(
        self,
        school: str,
        college: str,
        entry_urls: list[str],
        target_year: int,
    ) -> list[dict[str, str]]:
        """从官方入口页与可选搜索发现中筛选推免候选链接（仅白名单主机）。"""

        max_candidates = int(getattr(self.settings, "policy_verify_max_candidates", 5) or 5)
        max_pages = int(getattr(self.settings, "policy_verify_max_pages_per_college", 3) or 3)
        discovered: list[dict[str, str]] = []
        seen: set[str] = set()
        year_tokens = {str(target_year), str(target_year - 1)}

        def add(item: dict[str, Any], *, require_whitelist: bool = True) -> None:
            url = str(item.get("url") or "").strip()
            if not url or url in seen or not _safe_http_url(url):
                return
            if require_whitelist and not host_allowed(url, self.allowed_hosts):
                return
            seen.add(url)
            discovered.append(
                {
                    "url": url,
                    "title": str(item.get("title") or item.get("text") or "").strip()[:200],
                    "source_page": str(item.get("source_page") or ""),
                }
            )

        for page_index, entry in enumerate(entry_urls[:max_pages]):
            page = self.fetch(entry)
            if not page.get("ok"):
                continue
            for link in page.get("links") or []:
                if not isinstance(link, dict):
                    continue
                label = f"{link.get('text') or ''} {link.get('url') or ''}"
                if not any(keyword in label for keyword in _LINK_KEYWORDS):
                    continue
                url = urljoin(str(page.get("final_url") or entry), str(link.get("url") or ""))
                if not any(token in label for token in year_tokens) and not any(k in label for k in ("推免", "推荐免试", "免试攻读", "接收")):
                    continue
                add({"url": url, "title": label, "source_page": entry})
            if page_index == 0 and not discovered and page.get("text"):
                # 入口页本身可能就是政策通知页
                add({"url": page.get("final_url") or entry, "title": page.get("title") or "", "source_page": entry})

        if self.search_provider is not None:
            domains = [entry.split("://", 1)[-1].split("/", 1)[0] for entry in entry_urls if "://" in entry][:2]
            for item in self.search_provider(f"{school} {college} 推免 实施细则", domains) or []:
                if isinstance(item, dict):
                    add(item)
        return discovered[:max_candidates]


def _extract_page_policy(
    *,
    school: str,
    college: str,
    target_year: int,
    page: dict[str, Any],
    source_url: str,
) -> dict[str, Any]:
    title = str(page.get("title") or "").strip()[:200]
    raw_text = str(page.get("text") or "")
    content_type = str(page.get("content_type") or "").lower()
    final_url = str(page.get("final_url") or source_url)
    haystack = f"{title} {raw_text}"
    if not final_url.startswith(("http://", "https://")):
        final_url = source_url
    if not any(keyword in haystack for keyword in _POLICY_KEYWORDS):
        return {"status": "content_mismatch", "reason_code": "policy_keyword_missing", "source_url": final_url}
    school_core = _school_core(school)
    college_core = _college_core(college)
    compact = _normalize(haystack)
    if school_core and _normalize(school_core) not in compact and (not college_core or _normalize(college_core) not in compact):
        return {"status": "content_mismatch", "reason_code": "school_or_college_missing", "source_url": final_url}
    if college_core and _normalize(college_core) not in compact and _normalize(school) not in compact:
        return {"status": "content_mismatch", "reason_code": "college_mismatch", "source_url": final_url}
    year = _extract_year(title, raw_text, target_year)
    if year is None:
        return {"status": "year_unknown", "reason_code": "year_unknown", "source_url": final_url, "evidence_excerpt": raw_text[:240]}
    if year not in {target_year, target_year - 1}:
        return {"status": "out_of_window", "reason_code": "out_of_window", "source_url": final_url, "found_year": year, "evidence_excerpt": raw_text[:240]}
    chinese_chars = len(re.findall(r"[一-鿿]", raw_text))
    if content_type == "application/pdf" and chinese_chars < 30:
        return {"status": "reference_only", "reason_code": "pdf_unreadable", "source_url": final_url, "document_title": title or f"{school}{college}推免政策文件", "evidence_excerpt": raw_text[:240]}
    clauses = _extract_clauses(raw_text)
    if len(clauses) < 2 and content_type == "application/pdf":
        return {"status": "reference_only", "reason_code": "pdf_unreadable", "source_url": final_url, "document_title": title or f"{school}{college}推免政策文件", "evidence_excerpt": raw_text[:240]}
    if not title:
        first_line = next((line.strip() for line in raw_text.splitlines() if line.strip()), "")
        title = first_line[:200] or f"{school}{college}{year}年推免政策"
    summary = "；".join(
        clause["text"] for clause in clauses[:3]
    )[:500] or re.sub(r"\s+", " ", raw_text[:300]).strip()
    policy_id = "pol_online_" + hashlib.sha1(f"{school}|{college}|{year}|{final_url}".encode("utf-8")).hexdigest()[:12]
    source_name = f"{school}{college}官网"
    data = {
        "id": policy_id,
        "title": title,
        "credibility": "pending_verification",
        "applicable_year": year,
        "source": {
            "name": source_name,
            "url": final_url,
            "published_at": _extract_published_at(title, raw_text),
            "collected_at": _today(),
            "note": "按官方域名白名单只读抓取并核对原文摘录生成，未写回知识库数据文件。",
        },
        "confidence_note": "来自学院官网公开通知页面，条文为原文摘录，具体以官网最新通知为准。",
        "tags": [school, college, "推免", str(year)],
        "updated_at": _today(),
        "scope": "college",
        "school": school,
        "college": college,
        "policy_year": year,
        "document_title": title,
        "summary": summary,
        "clauses": clauses,
        "notice_kind": _infer_notice_kind(title),
        "hidden": False,
    }
    wrapped = {
        "id": policy_id,
        "title": title,
        "category": "policy",
        "applicable_year": year,
        "credibility": "pending_verification",
        "credibility_label": "【待核验】",
        "credibility_note": data["confidence_note"],
        "source": data["source"],
        "tags": data["tags"],
        "updated_at": data["updated_at"],
        "data": data,
    }
    return {
        "status": "online_verified",
        "reason_code": "online_verified",
        "source_url": final_url,
        "evidence_excerpt": summary[:500],
        "policy": wrapped,
        "document_title": title,
        "applicable_year": year,
    }


def _map_failure_status(reason_code: str | None) -> str:
    code = str(reason_code or "fetch_failed")
    if code in {"robots_disallowed", "robots_unavailable"}:
        return "robots_disallowed"
    if code in {"login_required", "captcha_required", "rate_limited", "access_blocked", "http_401", "http_403"}:
        return "access_blocked"
    if code in {"domain_not_whitelisted", "cross_host_redirect", "no_official_entry", "invalid_url"}:
        return "no_official_entry"
    if code in {"unsupported_content_type", "content_mismatch", "not_found", "http_error"}:
        return "content_mismatch"
    return "network_unavailable"


def verify_college_policy(
    *,
    school: str,
    college: str | None,
    target_year: int | None = None,
    university_data: dict[str, Any] | None = None,
    loader: Any | None = None,
    settings: Settings | None = None,
    verifier: PolicyVerifier | None = None,
    use_cache: bool = True,
    budget_seconds: float = 10.0,
) -> dict[str, Any]:
    """核验指定学院当年/去年推免政策：本地优先，缺失时按白名单官网检索，失败降级为缺口标注。"""

    settings = settings or get_effective_settings()
    current_year = int(target_year or settings.resolved_current_year)
    checked_at = _now_iso()
    local = retrieve_college_policies(
        school=school,
        college=college,
        target_year=current_year,
        loader=loader,
    )
    local_refs = [policy_ref_from_wrapped(entry, verification="local_pending" if entry.get("credibility") != "official_verified" else "local_verified") for entry in local["policies"]]
    base_result: dict[str, Any] = {
        "school": school,
        "college": college,
        "target_year": current_year,
        "window_years": local["window_years"],
        "checked_at": checked_at,
        "policies": local["policies"],
        "policy_refs": local_refs,
        "school_policies": local["school_policies"],
        "entry_urls": [],
        "source_url": None,
        "evidence_excerpt": None,
        "reason_code": None,
    }
    if local["status"] == "matched":
        return {
            **base_result,
            "verification_status": "local",
            "reason_code": "local_policy_found",
            "gap_note": None,
            "out_of_window_refs": [],
        }

    out_refs = [
        policy_ref_from_wrapped(entry, verification="reference_only", scope_note="超出当年/去年窗口的历史或未来年份资料，不作为当前政策依据")
        for entry in local.get("out_of_window") or []
    ]
    school_refs = [
        policy_ref_from_wrapped(entry, verification="reference_only", scope_note="校级政策/流程参考，不能替代学院接收条件")
        for entry in local.get("school_policies") or []
    ]
    base_result["out_of_window_refs"] = out_refs
    base_result["school_policy_refs"] = school_refs

    if not college:
        return {
            **base_result,
            "verification_status": "missing_college_policy",
            "reason_code": "college_missing",
            "gap_note": _GAP_NOTES["missing_college_policy"],
        }
    if not getattr(settings, "policy_verify_online_enabled", True):
        status = local["status"] if local["status"] in {"out_of_window", "school_only"} else "disabled"
        if status == "school_only":
            status = "disabled"
        return {
            **base_result,
            "verification_status": status,
            "reason_code": "online_disabled",
            "gap_note": _GAP_NOTES.get(status, _GAP_NOTES["disabled"]),
        }

    entry_urls = _entry_urls(school, college, university_data, settings)
    base_result["entry_urls"] = entry_urls
    cache_key = f"{_normalize(school)}|{_normalize(college)}|{current_year}|{'|'.join(entry_urls)}"
    ttl_seconds = max(1, int(getattr(settings, "policy_verify_cache_ttl_hours", 168) or 168)) * 3600
    if use_cache:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached and time.time() - cached[0] <= ttl_seconds:
                result = dict(cached[1])
                result["cached"] = True
                return result
    if not entry_urls:
        result = {
            **base_result,
            "verification_status": "no_official_entry",
            "reason_code": "no_official_entry",
            "gap_note": _GAP_NOTES["no_official_entry"],
        }
        if use_cache:
            with _CACHE_LOCK:
                _CACHE[cache_key] = (time.time(), dict(result))
        return result

    active = verifier or PolicyVerifier(settings=settings)
    if budget_seconds:
        active.deadline = time.monotonic() + max(1.0, float(budget_seconds))
    candidates = active.discover_candidates(school, college, entry_urls, current_year)
    max_pages = int(getattr(settings, "policy_verify_max_pages_per_college", 3) or 3)
    failure_status: str | None = None
    failure_reason: str | None = None
    last_source_url: str | None = entry_urls[0]
    reference_only: dict[str, Any] | None = None
    out_window_result: dict[str, Any] | None = None
    year_unknown_result: dict[str, Any] | None = None
    pages_checked = 0
    for candidate in candidates:
        if pages_checked >= max_pages:
            break
        url = candidate.get("url")
        if not url:
            continue
        if not host_allowed(url, active.allowed_hosts):
            failure_status = failure_status or "no_official_entry"
            failure_reason = failure_reason or "domain_not_whitelisted"
            continue
        pages_checked += 1
        page = active.fetch(url)
        last_source_url = str(page.get("final_url") or url)
        if not page.get("ok"):
            status = _map_failure_status(page.get("reason_code"))
            failure_status = failure_status or status
            failure_reason = failure_reason or str(page.get("reason_code") or "fetch_failed")
            continue
        extracted = _extract_page_policy(
            school=school,
            college=college,
            target_year=current_year,
            page=page,
            source_url=url,
        )
        status = extracted.get("status")
        if status == "online_verified" and extracted.get("policy"):
            result = {
                **base_result,
                "verification_status": "online_verified",
                "reason_code": "online_verified",
                "source_url": extracted.get("source_url"),
                "evidence_excerpt": extracted.get("evidence_excerpt"),
                "policies": [extracted["policy"]],
                "policy_refs": [
                    policy_ref_from_wrapped(extracted["policy"], verification="online_verified")
                ],
                "gap_note": None,
                "checked_pages": pages_checked,
            }
            if use_cache:
                with _CACHE_LOCK:
                    _CACHE[cache_key] = (time.time(), dict(result))
            return result
        if status == "reference_only":
            reference_only = {**extracted, "pages_checked": pages_checked}
            continue
        if status == "out_of_window":
            if out_window_result is None:
                out_window_result = {**extracted, "pages_checked": pages_checked}
            continue
        if status == "year_unknown":
            if year_unknown_result is None:
                year_unknown_result = {**extracted, "pages_checked": pages_checked}
            continue
        failure_reason = failure_reason or str(extracted.get("reason_code") or "content_mismatch")
        failure_status = failure_status or "content_mismatch"

    # 候选存在仍无匹配时按已获得的最具体证据降级
    if reference_only is not None:
        result = {
            **base_result,
            "verification_status": "reference_only",
            "reason_code": reference_only.get("reason_code") or "unparsed_official_file",
            "source_url": reference_only.get("source_url") or last_source_url,
            "evidence_excerpt": reference_only.get("evidence_excerpt"),
            "gap_note": _GAP_NOTES["reference_only"],
            "reference_document_title": reference_only.get("document_title"),
            "checked_pages": pages_checked,
        }
    elif out_window_result is not None:
        result = {
            **base_result,
            "verification_status": "out_of_window",
            "reason_code": "out_of_window",
            "source_url": out_window_result.get("source_url") or last_source_url,
            "evidence_excerpt": out_window_result.get("evidence_excerpt"),
            "found_year": out_window_result.get("found_year"),
            "out_of_window_refs": out_refs,
            "gap_note": _GAP_NOTES["out_of_window"],
            "checked_pages": pages_checked,
        }
    elif year_unknown_result is not None:
        result = {
            **base_result,
            "verification_status": "year_unknown",
            "reason_code": "year_unknown",
            "source_url": year_unknown_result.get("source_url") or last_source_url,
            "evidence_excerpt": year_unknown_result.get("evidence_excerpt"),
            "gap_note": _GAP_NOTES["year_unknown"],
            "checked_pages": pages_checked,
        }
    else:
        status = failure_status or ("content_mismatch" if not candidates else "network_unavailable")
        reason_code = failure_reason or ("no_candidate" if not candidates else "content_mismatch")
        result = {
            **base_result,
            "verification_status": status,
            "reason_code": reason_code,
            "source_url": last_source_url if status not in {"no_official_entry"} else entry_urls[0],
            "gap_note": _GAP_NOTES.get(status, _GAP_NOTES["content_mismatch"]),
            "checked_pages": pages_checked,
        }
    if use_cache:
        with _CACHE_LOCK:
            _CACHE[cache_key] = (time.time(), dict(result))
    return result


# ---------------------------------------------------------------------------
# 条文与用户档案确定性对照（仅明确强制数值门槛才可能 unmet）
# ---------------------------------------------------------------------------

def _float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _point(text: str, clause: dict[str, Any], policy_id: str | None, policy_title: str | None) -> dict[str, Any]:
    return {
        "text": text[:300],
        "topic": clause.get("topic") or "other",
        "evidence": str(clause.get("text") or "")[:300],
        "article_no": clause.get("article_no"),
        "policy_id": policy_id,
        "policy_title": policy_title,
    }


def _evaluate_english_alternatives(
    clause: dict[str, Any],
    profile: dict[str, Any],
    policy_id: str | None,
    policy_title: str | None,
) -> tuple[str, dict[str, Any]]:
    """英语条件“满足其一即可”的确定性判定：任一项满足即满足，全部已知项不满足且无未知项才判未满足。"""

    text = str(clause.get("text") or "")
    checks: list[tuple[str, float, float | None]] = []
    for label, pattern, field in (
        ("CET-4", r"(?:四级)[^。；;]{0,16}?(\d{3})", "cet4"),
        ("CET-6", r"(?:六级)[^。；;]{0,16}?(\d{3})", "cet6"),
    ):
        for match in re.finditer(pattern, text, re.I):
            checks.append((label, float(match.group(1)), _float(profile.get(field))))
    satisfied = [f"{label} {value:g}≥{threshold:g}" for label, threshold, value in checks if value is not None and value >= threshold]
    failed = [(label, threshold, value) for label, threshold, value in checks if value is not None and value < threshold]
    if satisfied:
        return "matched", _point("英语条件满足其一：" + "、".join(satisfied), clause, policy_id, policy_title)
    # 存在未填写成绩或非四六级替代项（雅思/托福/专四专八/GRE/英文论文）时只记待核对，不判不满足
    unknown_markers = ("专业四级", "专业八级", "TOEFL", "托福", "雅思", "GRE", "英文", "WSK", "PETS")
    has_unknown_alternative = any(marker.lower() in text.lower() for marker in unknown_markers)
    missing_fields = any(value is None for _label, _threshold, value in checks)
    if has_unknown_alternative or missing_fields or not checks:
        detail = "英语条件为多选一，部分成绩未填写或存在其他认可证明，待核对"
        if failed:
            detail += "（" + "、".join(f"{label} {value:g}<{threshold:g}" for label, threshold, value in failed) + "）"
        return "unknown", _point(detail, clause, policy_id, policy_title)
    return "unmet", _point(
        "英语条件未满足任一项：" + "、".join(f"{label} {value:g}<{threshold:g}" for label, threshold, value in failed),
        clause,
        policy_id,
        policy_title,
    )


def _evaluate_clause(
    clause: dict[str, Any],
    profile: dict[str, Any] | None,
    policy_id: str | None,
    policy_title: str | None,
) -> tuple[str, dict[str, Any]]:
    text = str(clause.get("text") or "").strip()
    topic = str(clause.get("topic") or _classify_topic(text))
    profile = profile or {}
    lowered = text.lower()
    if any(keyword in text for keyword in ("材料", "承诺书", "申请表", "报备", "提交")) or topic in {"materials", "timeline"}:
        return "unknown", _point("材料/时间类条款仅作办理参考，不单独作为排除条件", clause, policy_id, policy_title)
    if ("直博" in text or "博士" in text) and "硕士" not in text and "研究生" not in text.replace("博士研究生", ""):
        return "unknown", _point("该条款针对博士/直博申请，按硕士定位时仅作参考，不作为硬性排除条件", clause, policy_id, policy_title)

    rank_match = re.search(r"(?:排名|位次)[^。；;]{0,16}?(?:前|top|TOP)\s*(\d+(?:\.\d+)?)\s*%", text)
    if not rank_match:
        rank_match = re.search(r"(?:前|top|TOP)\s*(\d+(?:\.\d+)?)\s*%", text) if "排名" in text else None
    if rank_match or topic == "rank" or "排名" in text:
        if rank_match:
            threshold = float(rank_match.group(1))
            rank_value = _float(profile.get("rank_percent"))
            if rank_value is None:
                return "unknown", _point(f"政策要求专业排名前 {threshold:g}%，个人档案缺少专业排名，待核对", clause, policy_id, policy_title)
            if rank_value <= threshold:
                return "matched", _point(f"专业排名前 {rank_value:g}% 满足政策要求前 {threshold:g}%", clause, policy_id, policy_title)
            return "unmet", _point(f"专业排名前 {rank_value:g}% 未达到政策要求前 {threshold:g}%", clause, policy_id, policy_title)
        return "unknown", _point("排名条款为定性表述，需按学院当年通知核对", clause, policy_id, policy_title)

    gpa_match = re.search(r"(?:GPA|绩点|平均学分绩点|平均学分成绩)[^。；;]{0,14}?(?:不低于|达到|≥|>=|不少于|须达到|应达到)\s*(\d+(?:\.\d+)?)", text, re.I)
    if gpa_match:
        threshold = float(gpa_match.group(1))
        gpa = _float(profile.get("gpa"))
        scale = _float(profile.get("gpa_scale")) or 4.0
        if gpa is None or not scale:
            return "unknown", _point(f"政策要求 GPA/绩点不低于 {threshold:g}，个人档案缺少 GPA，待核对", clause, policy_id, policy_title)
        if threshold <= 5:
            ratio = gpa / scale
            required_ratio = threshold / scale
            ok = ratio + 1e-9 >= required_ratio
            detail = f"GPA {gpa:g}/{scale:g} 折合 {ratio*100:.1f}%，政策要求不低于 {threshold:g}/{scale:g}"
        elif threshold <= 100:
            ratio = gpa / scale
            ok = ratio * 100 + 1e-9 >= threshold
            detail = f"GPA 折合百分制 {ratio*100:.1f}，政策要求不低于 {threshold:g}"
        else:
            return "unknown", _point("GPA 阈值口径无法确定，需按学院原文核对", clause, policy_id, policy_title)
        if ok:
            return "matched", _point(detail + "（满足）", clause, policy_id, policy_title)
        return "unmet", _point(detail + "（未达到）", clause, policy_id, policy_title)

    or_markers = ("符合其中一条", "符合以下条件之一", "满足其中一条", "或以下条件之一")
    if any(marker in text for marker in or_markers) and any(k in text for k in ("英语", "四级", "六级", "雅思", "托福", "TOEFL", "IELTS")):
        return _evaluate_english_alternatives(clause, profile, policy_id, policy_title)

    cet6_match = re.search(r"(?:CET[- ]?6|英语六级|六级)[^。；;]{0,14}?(?:不低于|达到|≥|>=|以上|不少于)?\s*(\d{3})", text, re.I)
    if cet6_match:
        threshold = float(cet6_match.group(1))
        cet6 = _float(profile.get("cet6"))
        if cet6 is None:
            return "unknown", _point(f"政策要求 CET-6 {threshold:g} 分，个人档案未填写 CET-6，待核对", clause, policy_id, policy_title)
        if cet6 >= threshold:
            return "matched", _point(f"CET-6 {cet6:g} 达到政策要求 {threshold:g} 分", clause, policy_id, policy_title)
        return "unmet", _point(f"CET-6 {cet6:g} 未达到政策要求 {threshold:g} 分", clause, policy_id, policy_title)
    cet4_match = re.search(r"(?:CET[- ]?4|英语四级|四级)[^。；;]{0,14}?(?:不低于|达到|≥|>=|以上|不少于)?\s*(\d{3})", text, re.I)
    if cet4_match:
        threshold = float(cet4_match.group(1))
        cet4 = _float(profile.get("cet4"))
        if cet4 is None:
            return "unknown", _point(f"政策要求 CET-4 {threshold:g} 分，个人档案未填写 CET-4，待核对", clause, policy_id, policy_title)
        if cet4 >= threshold:
            return "matched", _point(f"CET-4 {cet4:g} 达到政策要求 {threshold:g} 分", clause, policy_id, policy_title)
        return "unmet", _point(f"CET-4 {cet4:g} 未达到政策要求 {threshold:g} 分", clause, policy_id, policy_title)

    if topic == "research" or any(k in text for k in ("科研", "论文", "专利", "学术成果")):
        has_research = bool(profile.get("publications") or profile.get("research_experiences"))
        if "加分" in text or "计入" in text or "可" in text:
            if has_research:
                return "matched", _point("已有科研经历/论文成果，符合科研加分项的参考条件", clause, policy_id, policy_title)
            return "unknown", _point("科研/论文加分项未填写，可按学院细则核对是否影响综合成绩", clause, policy_id, policy_title)
        if has_research:
            return "matched", _point("已有科研经历/论文成果", clause, policy_id, policy_title)
        return "unknown", _point("个人档案未填写科研/论文经历，待核对", clause, policy_id, policy_title)

    if topic == "competition" or any(k in text for k in ("竞赛", "比赛", "获奖")):
        has_comp = bool(profile.get("competitions"))
        if "加分" in text or "计入" in text or "可" in text:
            if has_comp:
                return "matched", _point("已有竞赛获奖记录，符合竞赛加分项的参考条件", clause, policy_id, policy_title)
            return "unknown", _point("竞赛获奖加分项未填写，可按学院细则核对是否影响综合成绩", clause, policy_id, policy_title)
        if has_comp:
            return "matched", _point("已有竞赛获奖记录", clause, policy_id, policy_title)
        return "unknown", _point("个人档案未填写竞赛获奖，待核对", clause, policy_id, policy_title)

    if topic in {"comprehensive_score", "eligibility"} or any(k in text for k in ("综合成绩", "综合评价", "推免资格", "应届", "基本条件")):
        return "unknown", _point("条款为资格/综合成绩构成说明，需结合学院排序与个人全部材料核对", clause, policy_id, policy_title)
    if lowered:
        return "unknown", _point("条款需按学院当年通知核对", clause, policy_id, policy_title)
    return "unknown", _point("条款内容为空", clause, policy_id, policy_title)


def evaluate_policy_match(
    entries: list[dict[str, Any]],
    profile: dict[str, Any] | None,
    *,
    policy_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按学院政策条文逐项对照用户档案，输出 satisfied/partial/unmet/unknown 与命中/未满足条文。

    硬性排除仅当官方条文明确给出强制数值门槛（排名百分比/GPA/英语分数）且档案明确不满足时成立；
    缺少档案字段、定性条款、材料/时间条款与政策缺失一律记 unknown，不判为不满足。
    """

    matched_points: list[dict[str, Any]] = []
    unmet_points: list[dict[str, Any]] = []
    unknown_points: list[dict[str, Any]] = []
    for entry in entries or []:
        data = entry.get("data") or entry
        clauses = data.get("clauses") or []
        if not clauses:
            continue
        policy_id = entry.get("id") or data.get("id")
        policy_title = data.get("document_title") or entry.get("title") or data.get("title")
        for clause in clauses:
            if not isinstance(clause, dict):
                continue
            outcome, point = _evaluate_clause(clause, profile, policy_id, policy_title)
            if outcome == "matched":
                matched_points.append(point)
            elif outcome == "unmet":
                unmet_points.append(point)
            else:
                unknown_points.append(point)
    if unmet_points:
        status = "unmet"
    elif matched_points and unknown_points:
        status = "partial"
    elif matched_points and not unknown_points:
        status = "satisfied"
    elif unknown_points:
        status = "unknown"
    elif entries:
        status = "satisfied" if not any((entry.get("data") or entry).get("clauses") for entry in entries) else "unknown"
    else:
        status = "unknown"
    # 无条文但有官方政策时：无硬性不满足，视为可参考（不冒充满足）
    if entries and not any((entry.get("data") or entry).get("clauses") for entry in entries):
        status = "unknown"
    refs = policy_refs if policy_refs is not None else [policy_ref_from_wrapped(entry, verification="local_verified") for entry in entries]
    return {
        "status": status,
        "recommended": status != "unmet",
        "matched_points": matched_points[:12],
        "unmet_points": unmet_points[:12],
        "unknown_points": unknown_points[:12],
        "policy_refs": refs,
        "has_policy": bool(entries),
    }
