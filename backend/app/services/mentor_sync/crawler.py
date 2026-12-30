"""单个学校/学院抓取单元编排：学院官网 → 师资列表 → 导师个人主页 → 规则校验候选。"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from app.core.config import Settings
from app.services.mentor_sync import fetcher as fetcher_module
from app.services.mentor_sync import llm as llm_module
from app.services.mentor_sync import parsers
from app.services.mentor_sync.fetcher import SafeFetcher, playwright_available, render_with_playwright
from app.services.mentor_sync.targets import host_allowed, official_hosts
from app.services.mentor_sync.validation import validate_candidate
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.mentor_sync.crawler")

STAGE_TARGET = "target_check"
STAGE_COLLEGE = "college_entry"
STAGE_FACULTY_LIST = "faculty_list"
STAGE_PROFILE = "profile"
STAGE_VALIDATION = "validation"


def today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def safe_target_url(url: str | None) -> str:
    """缺口记录中的 URL 仅保留协议/主机/路径，去除查询串与片段，避免记录敏感参数。"""

    if not url:
        return ""
    try:
        parsed = urlsplit(str(url).strip())
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))[:500]
    except ValueError:
        return str(url)[:500]


def normalize_profile_url(url: str | None) -> str:
    text = str(url or "").strip().lower()
    return text.rstrip("/")


def mentor_fingerprint(school: str, name: str, profile_source: str | None, list_url: str | None = None) -> str:
    key = "|".join([school.strip(), name.strip(), normalize_profile_url(profile_source) if profile_source else normalize_profile_url(list_url)])
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]


def _gap(stage: str, target_url: str, outcome: str, reason_code: str, reason_message: str, *, retryable: bool = False, attempts: int = 0) -> dict[str, Any]:
    return {
        "stage": stage,
        "target_url": safe_target_url(target_url),
        "outcome": outcome,
        "reason_code": reason_code,
        "reason_message": reason_message,
        "retryable": bool(retryable),
        "attempts": int(attempts or 0),
    }


def _result_from_fetch_error(fetch_result: Any, stage: str, *, default_reason: str | None = None) -> dict[str, Any]:
    return _gap(
        stage,
        fetch_result.url,
        fetch_result.outcome if fetch_result.outcome in {"skipped", "failed", "missing"} else "failed",
        fetch_result.reason_code or default_reason or "network_error",
        fetch_result.reason_message or "页面抓取失败",
        retryable=bool(fetch_result.retryable),
        attempts=int(getattr(fetch_result, "attempts", 0) or 0),
    )


def _try_playwright(url: str, allowed_hosts: set[str], settings: Settings) -> str | None:
    if not bool(getattr(settings, "mentor_sync_enable_playwright", True)):
        return None
    if not host_allowed(url, allowed_hosts):
        return None
    if not playwright_available():
        return None
    return render_with_playwright(url, allowed_hosts=allowed_hosts, timeout_ms=15000)


def crawl_unit(
    unit: dict[str, Any],
    *,
    settings: Settings | None = None,
    allowed_hosts: set[str] | None = None,
    mode: str = "rule",
    fetcher: SafeFetcher | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
    llm_invoke: Callable[..., Any] | None = None,
    max_pages: int | None = None,
    max_profiles: int | None = None,
) -> dict[str, Any]:
    """执行一个学校/学院的抓取流程；只返回候选与缺口，不直接写数据集。"""

    settings = settings or get_effective_settings()
    allowed_hosts = allowed_hosts if allowed_hosts is not None else official_hosts(settings)
    school = str(unit.get("school") or "")
    college = str(unit.get("college") or "")
    target_key = str(unit.get("target_key") or f"{school}|{college}")
    seed_url = str(unit.get("seed_url") or unit.get("faculty_url") or unit.get("college_url") or "").strip()
    max_pages = int(max_pages if max_pages is not None else getattr(settings, "mentor_sync_max_pages_per_unit", 20) or 20)
    max_profiles = int(max_profiles if max_profiles is not None else getattr(settings, "mentor_sync_max_profiles_per_unit", 120) or 120)
    mode = "llm_summary" if str(mode) == "llm_summary" else "rule"

    candidates: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    checkpoint: dict[str, Any] = dict(unit.get("checkpoint") or {})
    done_profiles: set[str] = set(checkpoint.get("done_profiles") or [])
    result_base: dict[str, Any] = {
        "target_key": target_key,
        "school": school,
        "college": college,
        "candidates": candidates,
        "gaps": gaps,
        "fetched_mentor_count": 0,
        "profile_count": 0,
        "llm_degraded_reason": None,
        "checkpoint": checkpoint,
        "pages_fetched": 0,
    }

    if not seed_url or not host_allowed(seed_url, allowed_hosts) or not unit.get("host_allowed", True):
        gaps.append(
            _gap(
                STAGE_TARGET,
                seed_url,
                "skipped",
                "domain_not_whitelisted",
                "目标学校/学院入口不在官方域名白名单内，未发起请求",
            )
        )
        result_base["status"] = "gap"
        result_base["stage"] = STAGE_TARGET
        return result_base

    own_fetcher = fetcher is None
    active_fetcher = fetcher or SafeFetcher(settings, allowed_hosts=allowed_hosts)
    try:
        entry = active_fetcher.fetch(seed_url, kind="list")
        result_base["pages_fetched"] += 1
        if not entry.ok:
            if entry.reason_code == "js_required":
                rendered = _try_playwright(seed_url, allowed_hosts, settings)
                if rendered:
                    entry = type(entry)(
                        url=entry.url, final_url=entry.final_url, status_code=200, html=rendered,
                        content_type="text/html", outcome="ok", attempts=entry.attempts, cached=False,
                    )
                else:
                    reason = "playwright_unavailable" if not playwright_available() else "js_required"
                    gaps.append(_gap(STAGE_COLLEGE, seed_url, "skipped", reason, "页面依赖 JS 渲染，当前环境无法渲染"))
                    result_base["status"] = "gap"
                    result_base["stage"] = STAGE_COLLEGE
                    return result_base
            else:
                gaps.append(_result_from_fetch_error(entry, STAGE_COLLEGE))
                result_base["status"] = "failed" if entry.outcome == "failed" else "gap"
                result_base["stage"] = STAGE_COLLEGE
                return result_base

        def _parse_page_maybe_render(page: Any) -> tuple[parsers.FacultyListResult, str, str, str | None]:
            parsed_list = parsers.parse_faculty_list(page.html, page.final_url)
            title = parsers.parse_html(page.html).title if page.html else ""
            if not parsed_list.is_faculty_list and parsers.is_faculty_page_title(title):
                rendered = _try_playwright(page.final_url or page.url, allowed_hosts, settings)
                if rendered:
                    rendered_list = parsers.parse_faculty_list(rendered, page.final_url)
                    if rendered_list.is_faculty_list:
                        return rendered_list, rendered, page.final_url, None
                    return parsed_list, rendered, page.final_url, "empty_faculty_list"
                reason = "playwright_unavailable" if not playwright_available() else "js_required"
                return parsed_list, page.html, page.final_url, reason
            return parsed_list, page.html, page.final_url, None

        list_result, list_html, list_url, dynamic_reason = _parse_page_maybe_render(entry)
        if not list_result.is_faculty_list:
            # 入口是学院官网：先在导航中寻找师资队伍/教师名录入口
            faculty_links = parsers.find_faculty_links(list_html or entry.html, list_url or entry.final_url)
            chosen_html: str | None = None
            chosen_url = ""
            dynamic_reasons: list[str] = []
            for link in faculty_links[:4]:
                if not host_allowed(link, allowed_hosts):
                    continue
                page = active_fetcher.fetch(link, kind="list")
                result_base["pages_fetched"] += 1
                if page.ok:
                    parsed_list, page_html, page_url, dyn = _parse_page_maybe_render(page)
                    if parsed_list.is_faculty_list:
                        list_result = parsed_list
                        list_html = page_html
                        list_url = page_url
                        chosen_html = page_html
                        chosen_url = page_url
                        dynamic_reason = None
                        break
                    if dyn:
                        dynamic_reasons.append(dyn)
                    if chosen_html is None:
                        chosen_html = page_html
                        chosen_url = page_url
                elif page.outcome == "skipped":
                    gaps.append(_result_from_fetch_error(page, STAGE_FACULTY_LIST))
                elif page.outcome == "failed":
                    gaps.append(_result_from_fetch_error(page, STAGE_FACULTY_LIST))
            if not list_result.is_faculty_list:
                if chosen_html is not None:
                    # 有些学院把教师卡片直接嵌在首页，二次按首页解析（不强行指定标题，避免把通知页/栏目页当作师资列表）
                    fallback = parsers.parse_faculty_list(chosen_html, chosen_url or entry.final_url)
                    if fallback.is_faculty_list:
                        list_result = fallback
                        list_url = chosen_url or entry.final_url
                if not list_result.is_faculty_list:
                    if dynamic_reasons:
                        reason = dynamic_reasons[0]
                        gaps.append(
                            _gap(
                                STAGE_FACULTY_LIST,
                                list_url or seed_url,
                                "skipped",
                                reason,
                                "师资列表页依赖 JS 动态渲染，未能获取教师列表" if reason != "empty_faculty_list" else "师资列表页渲染后仍未解析到教师列表",
                                retryable=True,
                            )
                        )
                    elif not faculty_links:
                        gaps.append(
                            _gap(
                                STAGE_FACULTY_LIST,
                                seed_url,
                                "missing",
                                "no_faculty_list",
                                "学院官网未找到公开师资队伍/教师名录入口",
                                retryable=False,
                            )
                        )
                    else:
                        gaps.append(
                            _gap(
                                STAGE_FACULTY_LIST,
                                list_url or seed_url,
                                "missing",
                                "empty_faculty_list",
                                "师资列表页未解析到教师姓名与个人主页链接",
                                retryable=True,
                            )
                        )
                    result_base["status"] = "gap"
                    result_base["stage"] = STAGE_FACULTY_LIST
                    return result_base

        # 分页抓取师资列表
        all_entries: dict[str, parsers.FacultyEntry] = {}
        for item in list_result.entries:
            all_entries[item.name] = item
        visited_pages: set[str] = {normalize_profile_url(list_url)}
        pending_pages = [p for p in list_result.next_pages if normalize_profile_url(p) not in visited_pages]
        pages_done = 1
        while pending_pages and pages_done < max_pages:
            if should_stop and should_stop():
                break
            next_url = pending_pages.pop(0)
            if not host_allowed(next_url, allowed_hosts) or normalize_profile_url(next_url) in visited_pages:
                continue
            visited_pages.add(normalize_profile_url(next_url))
            page = active_fetcher.fetch(next_url, kind="list")
            result_base["pages_fetched"] += 1
            pages_done += 1
            if not page.ok:
                if page.outcome == "skipped":
                    gaps.append(_result_from_fetch_error(page, STAGE_FACULTY_LIST))
                continue
            parsed_page = parsers.parse_faculty_list(page.html, page.final_url)
            for item in parsed_page.entries:
                existing = all_entries.get(item.name)
                if existing is None or (not existing.profile_url and item.profile_url):
                    all_entries[item.name] = item
            for link in parsed_page.next_pages:
                if normalize_profile_url(link) not in visited_pages:
                    pending_pages.append(link)
            if on_checkpoint:
                checkpoint["list_pages_done"] = sorted(visited_pages)
                on_checkpoint(checkpoint)

        entries = list(all_entries.values())
        if not entries:
            gaps.append(
                _gap(
                    STAGE_FACULTY_LIST,
                    list_url,
                    "missing",
                    "empty_faculty_list",
                    "师资列表页未解析到教师姓名与个人主页链接",
                    retryable=True,
                )
            )
            result_base["status"] = "gap"
            result_base["stage"] = STAGE_FACULTY_LIST
            return result_base

        checkpoint["list_url"] = list_url
        checkpoint["list_pages_done"] = sorted(visited_pages)
        result_base["total_entries"] = len(entries)
        llm_configured = bool(getattr(settings, "llm_configured", False))
        llm_observed_degraded: str | None = None
        processed = 0
        stopped = False
        for item in entries:
            if should_stop and should_stop():
                stopped = True
                break
            if processed >= max_profiles:
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        list_url,
                        "skipped",
                        "profile_limit_reached",
                        f"单个学院个人主页抓取数量达到上限 {max_profiles}，其余教师待后续单校重跑补抓",
                        retryable=True,
                    )
                )
                break
            if not item.profile_url:
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        list_url,
                        "missing",
                        "no_profile_link",
                        f"师资列表出现教师“{item.name}”但未提供个人主页链接，不编造主页",
                    )
                )
                continue
            profile_url = item.profile_url
            if normalize_profile_url(profile_url) in done_profiles:
                continue
            if normalize_profile_url(profile_url) in visited_pages or normalize_profile_url(profile_url) == normalize_profile_url(list_url):
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        list_url,
                        "missing",
                        "no_profile_link",
                        f"教师“{item.name}”的列表链接指向师资列表页本身，未作为个人主页，不编造主页",
                        retryable=False,
                    )
                )
                continue
            if any(
                marker in profile_url.lower()
                for marker in ("/xwdt/", "/tzgg/", "/news/", "/notice/", "/gonggao/", "donation", "foundation")
            ):
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        profile_url,
                        "skipped",
                        "not_personal_profile",
                        f"教师“{item.name}”的链接指向通知/新闻/捐赠等非个人主页页面，未作为主页",
                        retryable=False,
                    )
                )
                continue
            if not host_allowed(profile_url, allowed_hosts):
                gaps.append(_gap(STAGE_PROFILE, profile_url, "skipped", "domain_not_whitelisted", "个人主页链接不在官方域名白名单内"))
                continue
            processed += 1
            profile_fetch = active_fetcher.fetch(profile_url, kind="profile")
            result_base["pages_fetched"] += 1
            html_text = ""
            final_url = profile_fetch.final_url or profile_url
            if not profile_fetch.ok:
                if profile_fetch.reason_code == "js_required":
                    rendered = _try_playwright(profile_url, allowed_hosts, settings)
                    if rendered:
                        html_text = rendered
                        final_url = profile_url
                    else:
                        reason = "playwright_unavailable" if not playwright_available() else "js_required"
                        gap = _gap(STAGE_PROFILE, profile_url, "skipped", reason, "个人主页依赖 JS 渲染，当前环境无法渲染")
                        gaps.append(gap)
                        if on_checkpoint:
                            checkpoint.setdefault("gaps", []).append(gap)
                        continue
                else:
                    gap = _result_from_fetch_error(profile_fetch, STAGE_PROFILE)
                    gaps.append(gap)
                    if on_checkpoint:
                        done_profiles.add(normalize_profile_url(profile_url))
                        checkpoint["done_profiles"] = sorted(done_profiles)
                        on_checkpoint(checkpoint)
                    continue
            else:
                html_text = profile_fetch.html

            extract = parsers.parse_profile(
                html_text,
                url=final_url,
                expected_name=item.name,
                school=school,
                college=college,
            )
            done_profiles.add(normalize_profile_url(profile_url))
            if not extract.name_found or not parsers.is_valid_teacher_name(item.name):
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        final_url,
                        "missing",
                        "profile_unverified",
                        f"个人主页未能确认导师姓名“{item.name}”或姓名疑似栏目词，未生成候选",
                        retryable=True,
                    )
                )
                checkpoint["done_profiles"] = sorted(done_profiles)
                if on_checkpoint:
                    on_checkpoint(checkpoint)
                continue
            if not extract.is_personal_profile:
                gaps.append(
                    _gap(
                        STAGE_PROFILE,
                        final_url,
                        "missing",
                        "not_personal_profile",
                        f"页面未呈现“{item.name}”个人主页公开信息（职称/邮箱/研究方向/简介均缺失或为栏目/通知页），未生成候选",
                        retryable=True,
                    )
                )
                checkpoint["done_profiles"] = sorted(done_profiles)
                if on_checkpoint:
                    on_checkpoint(checkpoint)
                continue

            summary = extract.summary
            summary_source = "rule"
            llm_model = None
            title = extract.title
            interests = extract.research_interests
            field_evidence = dict(extract.field_evidence)
            llm_degraded = None
            should_try_llm = mode == "llm_summary" and (not summary or extract.summary_warning is not None or (not interests and not title))
            if should_try_llm:
                if not llm_configured:
                    llm_degraded = "llm_not_configured"
                else:
                    llm_result = llm_module.summarize_with_llm(
                        page_text=parsers.parse_html(html_text).text,
                        evidence_url=final_url,
                        expected_name=item.name,
                        school=school,
                        college=college,
                        title=title,
                        interests=interests,
                        settings=settings,
                        allowed_hosts=allowed_hosts,
                        invoke=llm_invoke,
                    )
                    if llm_result.get("ok"):
                        summary = llm_result["summary"]
                        title = llm_result.get("title") or title
                        interests = llm_result.get("research_interests") or interests
                        field_evidence.update(llm_result.get("field_evidence") or {})
                        summary_source = "llm"
                        llm_model = llm_result.get("model")
                    else:
                        llm_degraded = str(llm_result.get("error_code") or "llm_invalid_output")
            if llm_degraded:
                llm_observed_degraded = llm_observed_degraded or llm_degraded
                result_base["llm_degraded_reason"] = llm_observed_degraded

            confidence_parts = ["来自学院师资列表与个人主页公开信息（规则抽取）"]
            if extract.summary_warning:
                confidence_parts.append(extract.summary_warning)
            if llm_degraded:
                confidence_parts.append(f"大模型辅助已降级（{llm_degraded}），保留规则结果")
            if summary_source == "llm":
                confidence_parts.append("摘要由大模型辅助生成，已通过规则校验与证据核对，待人工审核")
            profile_source = final_url if host_allowed(final_url, allowed_hosts) else profile_url
            candidate = {
                "school": school,
                "college": college,
                "department": college,
                "name": item.name,
                "title": title,
                "research_interests": interests,
                "public_contact": extract.public_contact,
                "profile_source": profile_source,
                "homepage_status": "official_verified",
                "homepage_source": f"{school}{college}官网师资列表与个人主页",
                "homepage_note": "",
                "source_name": f"{school}{college}官网",
                "source_url": profile_source,
                "source_collected_at": today_iso(),
                "applicable_year": int(getattr(settings, "resolved_current_year", 2026) or 2026),
                "credibility": "pending_verification",
                "confidence_note": "；".join(part for part in confidence_parts if part),
                "summary": summary,
                "summary_source": summary_source,
                "llm_model": llm_model,
                "evidence_url": profile_source,
                "evidence_excerpt": extract.evidence_excerpt,
                "field_evidence": field_evidence,
                "tags": [school, college, *interests[:4]],
                "fingerprint": mentor_fingerprint(school, item.name, profile_source, list_url),
                "raw_facts": {
                    "list_url": safe_target_url(list_url),
                    "page_title": extract.page_title,
                    "summary_warning": extract.summary_warning,
                },
            }
            validation = validate_candidate(candidate, allowed_hosts=allowed_hosts)
            candidate["validation"] = validation
            candidate["status"] = validation["status"]
            candidates.append(candidate)
            result_base["profile_count"] = int(result_base.get("profile_count") or 0) + 1
            result_base["fetched_mentor_count"] = len({(c["school"], c["name"]) for c in candidates})
            checkpoint["done_profiles"] = sorted(done_profiles)
            if on_checkpoint:
                on_checkpoint(checkpoint)
            if should_stop and should_stop():
                stopped = True
                break

        if stopped:
            result_base["status"] = "pending"
            result_base["stage"] = STAGE_PROFILE
            result_base["checkpoint"] = checkpoint
            return result_base

        checkpoint["done_profiles"] = sorted(done_profiles)
        result_base["checkpoint"] = checkpoint
        result_base["fetched_mentor_count"] = len({(c["school"], c["name"]) for c in candidates})
        if candidates:
            result_base["status"] = "success"
            result_base["stage"] = STAGE_VALIDATION
        elif gaps and all(gap["outcome"] == "failed" for gap in gaps):
            result_base["status"] = "failed"
            result_base["stage"] = STAGE_PROFILE
        else:
            result_base["status"] = "gap"
            result_base["stage"] = STAGE_PROFILE
        return result_base
    finally:
        if own_fetcher:
            active_fetcher.close()
