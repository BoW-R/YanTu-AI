"""导师候选规则校验：发布前门禁（硬错误阻断）与非阻断警告。"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from app.services.crawl_verification_service import basic_url_safety, normalize_host
from app.services.mentor_sync.parsers import is_valid_teacher_name

VALID_HOMEPAGE_STATUS = {"official_verified", "provided_unverified", "missing"}
VALID_CREDIBILITY = {
    "official_verified", "pending_verification", "historical_reference",
    "ai_inference", "user_provided",
}
URL_RE = re.compile(r"https?://", re.IGNORECASE)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def host_allowed(url: str | None, allowed_hosts: set[str]) -> bool:
    if not url or not allowed_hosts:
        return False
    try:
        host = normalize_host(urlsplit(str(url).strip()).hostname)
    except ValueError:
        return False
    if not host:
        return False
    return any(host == base or host.endswith("." + base) for base in allowed_hosts)


def _evidence_haystack(candidate: dict[str, Any]) -> str:
    parts = [
        str(candidate.get("evidence_excerpt") or ""),
    ]
    field_evidence = candidate.get("field_evidence")
    if isinstance(field_evidence, dict):
        for entry in field_evidence.values():
            if isinstance(entry, dict):
                parts.append(str(entry.get("quote") or ""))
    return "\n".join(parts)


def validate_candidate(candidate: dict[str, Any], *, allowed_hosts: set[str]) -> dict[str, Any]:
    """校验候选字段并返回 `{status, errors, warnings}`；不访问网络。"""

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def add_error(code: str, field: str, message: str) -> None:
        errors.append({"code": code, "field": field, "message": message})

    def add_warning(code: str, field: str, message: str) -> None:
        warnings.append({"code": code, "field": field, "message": message})

    name = str(candidate.get("name") or "").strip()
    school = str(candidate.get("school") or "").strip()
    college = str(candidate.get("college") or "").strip()
    if not name:
        add_error("name_required", "name", "缺少导师姓名")
    elif not is_valid_teacher_name(name):
        add_error("invalid_name", "name", "姓名疑似导航栏目或非教师条目，已阻断")
    if not school:
        add_error("school_required", "school", "缺少学校")
    if not college:
        add_error("college_required", "college", "缺少学院/系所")

    haystack = _evidence_haystack(candidate)
    if name and haystack and name not in haystack:
        add_error("name_not_in_evidence", "name", "姓名未出现在页面证据文本中")
    if name and not haystack:
        add_error("evidence_missing", "evidence_excerpt", "缺少页面证据片段，无法核验字段")

    profile_source = str(candidate.get("profile_source") or "").strip()
    homepage_status = str(candidate.get("homepage_status") or "").strip()
    homepage_source = str(candidate.get("homepage_source") or "").strip()
    evidence_url = str(candidate.get("evidence_url") or "").strip()
    source_url = str(candidate.get("source_url") or "").strip()
    if homepage_status not in VALID_HOMEPAGE_STATUS:
        add_error("invalid_homepage_status", "homepage_status", "homepage_status 取值非法")
    if profile_source:
        safety = basic_url_safety(profile_source)
        if not safety["passed"]:
            add_error("unsafe_profile_url", "profile_source", "主页链接格式或主机不安全")
        elif not host_allowed(profile_source, allowed_hosts):
            add_error("profile_domain_not_whitelisted", "profile_source", "主页链接不在官方域名白名单内")
        if not homepage_source:
            add_error("homepage_source_required", "homepage_source", "填写主页链接时必须记录主页来源")
    if homepage_status == "official_verified":
        if not profile_source:
            add_error("verified_without_profile", "profile_source", "official_verified 必须提供官方主页链接")
        if not evidence_url or not host_allowed(evidence_url, allowed_hosts):
            add_error("evidence_url_not_official", "evidence_url", "official_verified 缺少白名单内证据页面 URL")
        if name and haystack and name not in haystack:
            add_error("verified_name_not_found", "name", "主页证据中未匹配到导师姓名")
    if homepage_status == "missing" and profile_source:
        add_error("missing_with_profile", "profile_source", "homepage_status=missing 时不得填写主页链接")
    if homepage_status == "missing":
        add_warning("homepage_missing", "profile_source", "未确认官方个人主页，主页面留空并记录缺口")
    for field, value in (("evidence_url", evidence_url), ("source_url", source_url)):
        if value:
            safety = basic_url_safety(value)
            if not safety["passed"]:
                add_error("unsafe_url", field, f"{field} 链接格式或主机不安全")

    credibility = str(candidate.get("credibility") or "pending_verification")
    if credibility not in VALID_CREDIBILITY:
        add_error("invalid_credibility", "credibility", "credibility 取值非法")

    research = candidate.get("research_interests")
    if research is None:
        research = []
    if not isinstance(research, list):
        add_error("invalid_research_interests", "research_interests", "研究方向需为字符串列表")
        research = []
    normalized_evidence = normalize_text(candidate.get("evidence_excerpt") or "")
    field_evidence = candidate.get("field_evidence") if isinstance(candidate.get("field_evidence"), dict) else {}
    for field in ("title", "public_contact"):
        value = str(candidate.get(field) or "").strip()
        if not value:
            continue
        quote = normalize_text((field_evidence.get(field) or {}).get("quote") if isinstance(field_evidence.get(field), dict) else "")
        values = [part.strip() for part in re.split(r"[、,，/\s]+", value) if part.strip()] if field == "title" else [value]
        for part in values:
            if normalized_evidence and normalize_text(part) not in normalized_evidence and (not quote or normalize_text(part) not in quote):
                add_error("field_not_supported", field, f"{field} 未能在页面证据中匹配，疑似编造")
                break
    for interest in research[:12]:
        if not isinstance(interest, str) or not interest.strip():
            add_error("invalid_research_interest", "research_interests", "研究方向包含空项")
            break
        if normalized_evidence and normalize_text(interest) not in normalized_evidence:
            add_warning("research_interest_not_in_excerpt", "research_interests", "部分研究方向未出现在证据摘录中，请人工核对")

    summary = str(candidate.get("summary") or "").strip()
    summary_source = str(candidate.get("summary_source") or "rule")
    if summary:
        if len(summary) > 200:
            add_warning("summary_too_long", "summary", "摘要超过 200 字，建议精简")
        elif len(summary) < 100:
            add_warning("summary_short", "summary", "摘要不足 100 字，建议补充")
        if URL_RE.search(summary) or EMAIL_RE.search(summary):
            if summary_source == "llm":
                add_error("summary_contains_link_or_email", "summary", "模型摘要不得包含链接或邮箱")
            else:
                add_warning("summary_contains_link_or_email", "summary", "摘要包含链接或邮箱，请人工确认")
    else:
        add_warning("summary_missing", "summary", "缺少简单摘要")

    if summary_source == "llm":
        if not (100 <= len(summary) <= 200):
            add_error("llm_summary_length", "summary", "模型摘要长度必须为 100~200 字")
        field_evidence = candidate.get("field_evidence") if isinstance(candidate.get("field_evidence"), dict) else {}
        summary_ev = field_evidence.get("summary") if isinstance(field_evidence.get("summary"), dict) else {}
        quote = str(summary_ev.get("quote") or "")
        ev_url = str(summary_ev.get("url") or "")
        if not quote:
            add_error("llm_evidence_missing", "summary", "模型摘要缺少原文证据片段")
        elif normalized_evidence and normalize_text(quote) not in normalized_evidence:
            add_error("llm_evidence_mismatch", "summary", "模型摘要证据片段未在原文中出现")
        if ev_url and ev_url != evidence_url:
            add_error("llm_evidence_url_mismatch", "summary", "模型证据 URL 与来源页面不一致")
        if not str(candidate.get("llm_model") or "").strip():
            add_warning("llm_model_missing", "llm_model", "模型摘要未记录模型名称")

    return {
        "status": "blocked" if errors else "pending_review",
        "errors": errors,
        "warnings": warnings,
    }
