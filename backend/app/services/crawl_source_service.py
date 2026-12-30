"""抓取来源服务：保研信息网目标院校推免信息与苏大各学院官网保研政策发现。

合规边界：只走目标站点正常只读流程；遇验证码/登录失效/限频/403/429 立即停止该站点并记录中文原因，
不绕过登录或验证码，不编造任何链接；来自页面真实 `<a href>` 的链接才进入候选池。
"""
from __future__ import annotations

import logging
import re
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import CrawlTask, CuratedLink
from app.services import credential_service, curated_link_service
from app.services.baoyanwang_service import BaoyanwangError, HttpBaoyanwangAdapter
from app.services.crawl_verification_service import (
    POLICY_KEYWORDS,
    get_college_sites,
    load_official_domains,
    normalize_host,
    normalize_url_key,
)
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.crawl.sources")

_LOGIN_MARKERS = ("请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录", "请重新登录")
_CAPTCHA_MARKERS = ("验证码", "人机验证", "滑动验证", "captcha", "geetest", "recaptcha")
_RATE_LIMIT_MARKERS = ("请求过于频繁", "操作过于频繁", "访问频繁", "频率限制", "too many requests")
_LISTING_KEYWORDS = ("通知公告", "通知", "公告", "招生", "推免", "保研", "政策", "工作", "研究生")


def _default_sleep(seconds: float) -> None:
    """站点限速等待（测试可 monkeypatch `_sleep` 为空实现）。"""

    time.sleep(seconds)


_sleep = _default_sleep


class _AnchorParser(HTMLParser):
    """提取页面标题、锚点文本、href 与所在容器上下文文本。"""

    def __init__(self) -> None:
        super().__init__()
        self.title_parts: list[str] = []
        self._in_title = False
        self._skip_depth = 0
        self.anchors: list[dict[str, str]] = []
        self._stack: list[dict[str, Any]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []
        self._current_capture: list[str] = []
        self._current_parent_context: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript"}:
            self._skip_depth += 1
            return
        if tag_l == "title":
            self._in_title = True
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_l == "a":
            self._current_href = attr_map.get("href")
            self._current_text = []
            self._current_parent_context = " ".join(
                "".join(str(part) for part in frame["items"])[-300:] for frame in self._stack[-2:]
            )
        elif tag_l in {"li", "article", "tr", "div", "p"}:
            self._stack.append({"anchor_start": len(self.anchors), "items": []})

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if tag_l == "title":
            self._in_title = False
            return
        if tag_l == "a" and self._current_href is not None:
            text = re.sub(r"\s+", " ", "".join(self._current_text)).strip()
            if text:
                self.anchors.append(
                    {
                        "href": self._current_href,
                        "text": text,
                        "context": self._current_parent_context,
                    }
                )
            self._current_href = None
            self._current_text = []
            self._current_parent_context = ""
        elif tag_l in {"li", "article", "tr", "div", "p"} and self._stack:
            frame = self._stack.pop()
            context = re.sub(r"\s+", " ", " ".join(str(part) for part in frame["items"]))[-400:]
            for anchor in self.anchors[int(frame["anchor_start"]) :]:
                if not anchor["context"]:
                    anchor["context"] = context

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._current_href is not None:
            self._current_text.append(data)
        for frame in self._stack:
            frame["items"].append(data)


def _has_policy_keyword(text: str) -> bool:
    lowered = (text or "").lower()
    return any(kw.lower() in lowered for kw in POLICY_KEYWORDS)


def _detect_blocked(html: str, status_code: int) -> tuple[str, str] | None:
    """检测登录/验证码/限频/禁止访问状态，返回 (status, 中文原因) 或 None。"""

    lowered = (html or "").lower()
    if status_code == 429 or any(marker.lower() in lowered for marker in _RATE_LIMIT_MARKERS):
        return "skipped", "站点触发访问限频（HTTP 429），已停止抓取该站点，未绕过限制"
    if any(marker.lower() in lowered for marker in _CAPTCHA_MARKERS):
        return "skipped", "站点要求验证码/人机验证，已停止抓取该站点，未绕过验证"
    if status_code in (401, 403) or any(marker in (html or "") for marker in _LOGIN_MARKERS):
        return "skipped", "站点要求登录或禁止访问，已停止抓取该站点，未绕过登录"
    return None


def fetch_baoyanwang_candidates(
    settings: Settings | None = None,
    target_schools: list[str] | None = None,
    max_candidates: int = 30,
    *,
    adapter: Any | None = None,
) -> dict[str, Any]:
    """从保研信息网拉取目标院校推免信息候选；凭证缺失/验证码/登录失效/限频向上抛 BaoyanwangError。"""

    settings = settings or get_effective_settings()
    target_schools = [str(s).strip() for s in (target_schools or []) if str(s).strip()]
    credentials = credential_service.load_baoyanwang_credentials()
    baoyanwang_adapter = adapter or HttpBaoyanwangAdapter(settings=settings)
    limit = max(1, min(100, int(max_candidates or 30)))
    try:
        result = baoyanwang_adapter.fetch_updates(credentials, max_items=max(limit * 4, 40))
    finally:
        close = getattr(baoyanwang_adapter, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    items = result.get("items") if isinstance(result, dict) else []
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        haystack = f"{title} {summary}"
        if not _has_policy_keyword(haystack):
            continue
        matched_school = next((school for school in target_schools if school in haystack), None)
        if target_schools and matched_school is None:
            continue
        key = normalize_url_key(url)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            {
                "source_type": "baoyanwang",
                "source_name": "保研信息网",
                "source_url": url,
                "candidate_url": url,
                "title": title[:256] or "保研信息网推免信息",
                "school": matched_school,
                "college": None,
                "applicable_year": item.get("applicable_year"),
                "policy_type": "transfer_policy",
                "published_date": str(item.get("updated_at") or "")[:32] or None,
                "summary": summary[:2000],
                "content_excerpt": summary[:4000],
                "source_page_links": [url],
            }
        )
        if len(candidates) >= limit:
            break
    return {
        "candidates": candidates,
        "fetched": len(items or []),
        "skipped": result.get("skipped", 0) if isinstance(result, dict) else 0,
    }


def _get_suda_client(settings: Settings, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """构造苏大官网只读客户端（测试可 monkeypatch）。"""

    timeout = float(getattr(settings, "crawl_timeout_seconds", 10.0) or 10.0)
    return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)


def _fetch_page(client: httpx.Client, url: str) -> tuple[httpx.Response | None, str | None]:
    """只读 GET 并手动跟随最多 3 次同主机重定向；跨主机重定向视为失败。"""

    current = url
    origin_host = normalize_host(urlparse(url).hostname)
    for _ in range(4):
        response = client.get(current, headers={"User-Agent": "YanTuAI-Crawl/1.0"})
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("location")
            if not location:
                return None, "重定向缺少位置信息"
            target = urljoin(current, location)
            if normalize_host(urlparse(target).hostname) != origin_host:
                return None, "跨主机重定向，已中止"
            current = target
            continue
        return response, None
    return None, "重定向次数过多"


def discover_suda_candidates(
    settings: Settings | None = None,
    target_schools: list[str] | None = None,
    *,
    sites: list[dict[str, str]] | None = None,
    max_candidates: int = 30,
    transport: httpx.BaseTransport | None = None,
    sleep: Any | None = None,
) -> dict[str, Any]:
    """遍历苏大各学院官网入口发现推免/保研政策候选；单站点失败/受限时跳过并记录原因。"""

    settings = settings or get_effective_settings()
    resolved_sites = sites if sites is not None else get_college_sites(settings)
    limit = max(1, min(100, int(max_candidates or 30)))
    max_pages = max(1, int(getattr(settings, "crawl_max_pages_per_site", 5) or 5))
    sleep_fn = sleep or _sleep
    del target_schools  # 苏大各学院官网默认覆盖全部配置的学院入口
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    site_results: list[dict[str, Any]] = []
    if not resolved_sites:
        return {"candidates": [], "site_results": [], "notice": "未配置苏大各学院官网入口"}
    try:
        client = _get_suda_client(settings, transport)
    except Exception:  # noqa: BLE001
        return {
            "candidates": [],
            "site_results": [
                {"name": "苏大各学院官网", "url": "", "status": "failed", "detail": "无法初始化抓取客户端"}
            ],
            "notice": "无法初始化抓取客户端",
        }
    try:
        for site in resolved_sites:
            site_name = str(site.get("name") or "苏州大学学院官网").strip()
            site_url = str(site.get("url") or "").strip()
            site_host = normalize_host(site.get("host") or urlparse(site_url).hostname)
            if not site_url or not site_host:
                site_results.append({"name": site_name, "url": site_url, "status": "skipped", "detail": "入口地址无效"})
                continue
            page_queue = [site_url]
            visited: set[str] = set()
            site_candidates = 0
            blocked_detail: str | None = None
            request_error: str | None = None
            pages_fetched = 0
            while page_queue and pages_fetched < max_pages and len(candidates) < limit:
                page_url = page_queue.pop(0)
                page_key = normalize_url_key(page_url)
                if page_key in visited:
                    continue
                visited.add(page_key)
                if pages_fetched > 0:
                    sleep_fn(1.0)
                try:
                    response, redirect_error = _fetch_page(client, page_url)
                except httpx.TimeoutException:
                    site_results.append({"name": site_name, "url": site_url, "status": "skipped", "detail": "站点访问超时，已跳过该站点"})
                    blocked_detail = "timeout"
                    break
                except httpx.HTTPError:
                    site_results.append({"name": site_name, "url": site_url, "status": "skipped", "detail": "无法连接站点，已跳过该站点"})
                    blocked_detail = "network_error"
                    break
                if redirect_error or response is None:
                    site_results.append({"name": site_name, "url": site_url, "status": "skipped", "detail": redirect_error or "访问失败"})
                    blocked_detail = redirect_error or "fetch_failed"
                    break
                pages_fetched += 1
                html = response.text or ""
                blocked = _detect_blocked(html, response.status_code)
                if blocked is not None:
                    status, detail = blocked
                    site_results.append({"name": site_name, "url": site_url, "status": status, "detail": detail})
                    blocked_detail = detail
                    break
                if response.status_code == 404:
                    site_results.append({"name": site_name, "url": site_url, "status": "failed", "detail": "入口页面不存在（404）"})
                    request_error = "not_found"
                    break
                if response.status_code >= 400:
                    site_results.append({"name": site_name, "url": site_url, "status": "failed", "detail": f"站点返回状态码 {response.status_code}"})
                    request_error = f"http_{response.status_code}"
                    break
                parser = _AnchorParser()
                try:
                    parser.feed(html)
                except Exception:  # noqa: BLE001
                    site_results.append({"name": site_name, "url": site_url, "status": "failed", "detail": "页面解析失败"})
                    request_error = "parse_error"
                    break
                page_title = re.sub(r"\s+", " ", " ".join(parser.title_parts)).strip()[:200]
                for anchor in parser.anchors:
                    href = str(anchor.get("href") or "").strip()
                    text = str(anchor.get("text") or "").strip()
                    context = str(anchor.get("context") or "").strip()
                    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                        continue
                    absolute = urljoin(page_url, href)
                    parsed = urlparse(absolute)
                    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                        continue
                    host = normalize_host(parsed.hostname)
                    if host != site_host and not host.endswith(".suda.edu.cn") and host != "suda.edu.cn":
                        continue
                    combined = f"{text} {context}"
                    # 站内通知/政策列表页可作为第二层入口（最多 max_pages 页）
                    if (
                        len(page_queue) + pages_fetched < max_pages
                        and normalize_url_key(absolute) not in visited
                        and any(kw in combined for kw in _LISTING_KEYWORDS)
                        and len(text) <= 30
                        and not any(ext in parsed.path.lower() for ext in (".pdf", ".doc", ".docx", ".xls", ".xlsx"))
                    ):
                        if absolute not in page_queue:
                            page_queue.append(absolute)
                    if len(text) < 6 or not _has_policy_keyword(combined):
                        continue
                    key = normalize_url_key(absolute)
                    if key in seen_urls:
                        continue
                    if len(candidates) >= limit:
                        break
                    seen_urls.add(key)
                    snippet = f"{page_title} {context}".strip()[:2000]
                    candidates.append(
                        {
                            "source_type": "suda_college",
                            "source_name": site_name,
                            "source_url": page_url,
                            "candidate_url": absolute,
                            "title": text[:256],
                            "school": "苏州大学",
                            "college": site_name.replace("苏州大学", "").strip() or site_name,
                            "applicable_year": None,
                            "policy_type": "college_policy",
                            "published_date": None,
                            "summary": snippet,
                            "content_excerpt": snippet[:4000],
                            "source_page_links": list({page_url, absolute, *visited}),
                        }
                    )
                    site_candidates += 1
            if blocked_detail is None and request_error is None and pages_fetched > 0:
                site_results.append(
                    {
                        "name": site_name,
                        "url": site_url,
                        "status": "success",
                        "detail": f"已检查 {pages_fetched} 个页面，发现 {site_candidates} 条候选",
                    }
                )
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    return {"candidates": candidates, "site_results": site_results, "notice": None}


POLICY_TAG_TRANSFER = "院校推免政策"
POLICY_TAG_COLLEGE = "学院保研政策"
_FIXED_TAGS = {
    "保研政策",
    "推免",
    POLICY_TAG_TRANSFER,
    POLICY_TAG_COLLEGE,
    "官方核验",
    "招生信息",
    "保研信息网",
    "官方平台",
    "第三方平台",
    "经验分享",
    "院校参考",
    "导师信息",
}


def _short_college_name(name: str) -> str:
    text = str(name or "").strip()
    if text.startswith("苏州大学") and len(text) > len("苏州大学"):
        return text[len("苏州大学") :].strip()
    return text


def _load_visible_verified_links(db: Session | None, settings: Settings) -> list[dict[str, Any]]:
    """读取公开可见且官方已核验的精选链接（无 DB 时回退只读种子文件）。"""

    if db is not None:
        try:
            rows = db.scalars(
                select(CuratedLink).where(
                    CuratedLink.credibility == "official_verified",
                    CuratedLink.display_status == "visible",
                )
            ).all()
            links = [
                {
                    "title": row.title,
                    "tags": list(row.tags or []),
                    "source_name": row.source_name or "",
                    "source_note": row.source_note or "",
                    "url": row.url,
                    "updated_date": row.updated_date,
                }
                for row in rows
            ]
            # 旧公开精选链接已重分类迁移到知识库条目（院校接收/苏大政策），覆盖统计需纳入这些条目
            from app.db.models import KnowledgeEntry

            migrated = db.scalars(
                select(KnowledgeEntry).where(
                    KnowledgeEntry.entry_type.in_(["policy_link", "suda_policy_link", "general_link"]),
                    KnowledgeEntry.credibility == "official_verified",
                    KnowledgeEntry.display_status == "visible",
                    KnowledgeEntry.deleted_at.is_(None),
                )
            ).all()
            for entry in migrated:
                tags = list(entry.tags or [])
                if entry.entry_type in {"policy_link", "suda_policy_link"} and POLICY_TAG_TRANSFER not in tags:
                    tags.append(POLICY_TAG_TRANSFER)
                if entry.college and entry.college not in tags:
                    tags.append(entry.college)
                if entry.entry_type == "suda_policy_link" and entry.college and POLICY_TAG_COLLEGE not in tags:
                    tags.append(POLICY_TAG_COLLEGE)
                links.append({
                    "title": entry.title,
                    "tags": tags,
                    "source_name": entry.source_name or "",
                    "source_note": entry.summary or "",
                    "url": entry.source_url or "",
                    "updated_date": entry.source_updated_at,
                })
            return links
        except Exception:  # noqa: BLE001
            logger.warning("读取精选链接覆盖统计失败，使用种子文件口径")
    links, _meta = curated_link_service.load_seed_file(getattr(settings, "curated_links_file", None))
    return [
        {
            "title": str(item.get("title") or ""),
            "tags": list(item.get("tags") or []),
            "source_name": str(item.get("source_name") or ""),
            "source_note": str(item.get("source_note") or ""),
            "url": str(item.get("url") or ""),
            "updated_date": item.get("updated_date"),
        }
        for item in links
        if isinstance(item, dict)
        and item.get("credibility") == "official_verified"
        and item.get("display_status") == "visible"
    ]


def _link_text(link: dict[str, Any]) -> str:
    return " ".join(
        [
            str(link.get("title") or ""),
            str(link.get("source_name") or ""),
            str(link.get("source_note") or ""),
            " ".join(str(tag) for tag in (link.get("tags") or [])),
        ]
    )


def _build_coverage_and_gaps(
    settings: Settings,
    domains: dict[str, Any],
    colleges: list[dict[str, str]],
    db: Session | None = None,
    configured_baoyanwang: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按公开库/种子数据与官方入口配置计算覆盖统计与动态中文缺口提示（不含任何凭证）。"""

    links = _load_visible_verified_links(db, settings)
    transfer_links = [link for link in links if POLICY_TAG_TRANSFER in (link.get("tags") or [])]
    college_links = [link for link in links if POLICY_TAG_COLLEGE in (link.get("tags") or [])]
    policy_links = transfer_links + college_links

    targets = [
        item.strip()
        for item in str(getattr(settings, "crawl_target_schools", "") or "").split(",")
        if item.strip()
    ]
    discovered_schools: set[str] = set()
    for link in transfer_links:
        for tag in link.get("tags") or []:
            text = str(tag or "").strip()
            if text and text not in _FIXED_TAGS and (
                text.endswith("大学") or text.endswith("研究院") or text.endswith("科学院")
            ):
                discovered_schools.add(text)
    covered_schools = sorted(
        {school for school in targets if any(school in _link_text(link) for link in transfer_links)}
        | discovered_schools
    )
    missing_schools = [school for school in targets if school not in covered_schools]
    if not targets:
        covered_schools = sorted(discovered_schools)

    covered_colleges: list[str] = []
    missing_colleges: list[str] = []
    for site in colleges:
        name = str(site.get("name") or "").strip()
        short = _short_college_name(name)
        matched = False
        for link in policy_links:
            tags = [str(tag).strip() for tag in (link.get("tags") or [])]
            source_name = str(link.get("source_name") or "").strip()
            if (name and (name in tags or source_name == name)) or (
                short and (short in tags or source_name in {short, f"苏州大学{short}"})
            ):
                matched = True
                break
        (covered_colleges if matched else missing_colleges).append(name)

    _seed_links, seed_meta = curated_link_service.load_seed_file(
        getattr(settings, "curated_links_file", None)
    )
    dates = [str(link.get("updated_date")) for link in policy_links if link.get("updated_date")]
    last_verified_at = (
        seed_meta.get("latest_verified_at")
        or seed_meta.get("verified_at")
        or (max(dates) if dates else None)
    )

    coverage = {
        "verified_policy_links": len(policy_links),
        "transfer_policy_links": len(transfer_links),
        "college_policy_links": len(college_links),
        "covered_schools": covered_schools,
        "missing_schools": missing_schools,
        "covered_colleges": covered_colleges,
        "missing_colleges": missing_colleges,
        "last_verified_at": last_verified_at,
    }

    gaps: list[dict[str, Any]] = []
    if not bool(getattr(settings, "crawl_enabled", True)):
        gaps.append(
            {
                "code": "crawl_disabled",
                "message": "一键抓取更新已关闭（CRAWL_ENABLED=false），当前无法抓取或发布新链接，既有公开数据保持不变。",
                "action": "如需恢复抓取，请管理员将运行配置 CRAWL_ENABLED 设为 true。",
            }
        )
    if not configured_baoyanwang:
        gaps.append(
            {
                "code": "baoyanwang_credentials_missing",
                "message": "未配置保研信息网访问凭证，目标院校推免信息自动抓取会跳过该来源；系统不绕过登录与验证码。",
                "action": "在服务器环境变量配置 BAOYANWANG_COOKIE 或 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD 后重试，或由管理员手动新增经官方来源核对的链接。",
            }
        )
    if len(policy_links) == 0:
        gaps.append(
            {
                "code": "no_verified_policy_links",
                "message": "公开库暂无经四类核验通过的院校接收推免政策或学院保研政策链接。",
                "action": "执行一键抓取更新，或在下方手动新增候选链接并经 URL 安全/可访问性/官方域名/内容匹配核验。",
            }
        )
    if missing_schools:
        gaps.append(
            {
                "code": "missing_target_schools",
                "target": "、".join(missing_schools),
                "message": f"以下目标院校暂无经核验的接收推免政策链接：{'、'.join(missing_schools)}。",
                "action": "通过一键抓取更新或管理员手动新增候选补充，未通过四类核验前不会公开。",
            }
        )
    if missing_colleges:
        gaps.append(
            {
                "code": "missing_college_sites",
                "target": "、".join(missing_colleges),
                "message": f"以下苏大官方学院入口暂无经核验的保研政策链接：{'、'.join(missing_colleges)}。",
                "action": "可在运营控制台手动新增候选链接，或等待后续一键抓取发现并核验。",
            }
        )
    if db is not None:
        try:
            latest_task = db.scalar(select(CrawlTask).order_by(CrawlTask.created_at.desc()).limit(1))
            if latest_task is not None and latest_task.status in ("failed", "cancelled"):
                reason = credential_service.redact_sensitive(
                    str(latest_task.error_message or latest_task.summary or "").strip()
                )
                state = "失败" if latest_task.status == "failed" else "取消"
                gaps.append(
                    {
                        "code": "last_crawl_failed" if latest_task.status == "failed" else "last_crawl_cancelled",
                        "message": f"最近一次抓取任务{state}，未发布新链接，既有公开数据保持不变。"
                        + (f"原因：{reason[:200]}" if reason else ""),
                        "action": "查看下方任务与候选记录，确认来源与网络后重试。",
                    }
                )
        except Exception:  # noqa: BLE001
            logger.warning("读取最近抓取任务状态失败，已忽略")
    return gaps, coverage


def sources_status(settings: Settings | None = None, db: Session | None = None) -> dict[str, Any]:
    """返回抓取来源配置状态、动态缺口提示与覆盖统计（不包含任何凭证值）。"""

    settings = settings or get_effective_settings()
    domains = load_official_domains(settings)
    colleges = get_college_sites(settings)
    configured = bool(getattr(settings, "baoyanwang_configured", False))
    gaps, coverage = _build_coverage_and_gaps(settings, domains, colleges, db=db, configured_baoyanwang=configured)
    default_targets = [
        item.strip()
        for item in str(getattr(settings, "crawl_target_schools", "") or "").split(",")
        if item.strip()
    ]
    if not default_targets:
        # 未显式配置目标院校时，默认覆盖官方域名清单中的全部高校（配合一键更新抓取更完整的信息）
        default_targets = sorted(
            {
                str(item.get("school") or "").strip()
                for item in (domains.get("schools") or [])
                if isinstance(item, dict) and str(item.get("school") or "").strip()
            }
        )
    return {
        "crawl_enabled": bool(getattr(settings, "crawl_enabled", True)),
        "default_target_schools": default_targets,
        "baoyanwang": {
            "configured": configured,
            "notice": (
                "已配置保研信息网访问凭证（仅内存使用，不落库不落日志）"
                if configured
                else "未配置保研信息网凭证：请在服务器环境变量设置 BAOYANWANG_COOKIE 或 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD；未配置时保研信息网来源将跳过，不绕过登录与验证码"
            ),
        },
        "suda_colleges": [
            {"name": site["name"], "url": site["url"], "configured": True, "host": site.get("host")}
            for site in colleges
        ],
        "official_domains": [
            {"host": item.get("host"), "type": item.get("type")}
            for item in (domains.get("domains") or [])
            if isinstance(item, dict)
        ],
        "gap_notice": (
            "学院官网入口仅包含已核对的官方入口；其他学院入口需管理员确认官网地址后在运行配置中补充，系统不编造链接。"
        ),
        "gaps": gaps,
        "coverage": coverage,
    }
