"""合规抓取网络层：官方域名白名单、robots.txt、单站点限速 ≥1s、超时重试、页面缓存与 SSRF 防护。

所有请求（含重定向目标与 robots.txt）仅在 official_domains.json 白名单主机内发起；
遵守 robots.txt，不绕过登录、验证码或付费墙；遇到登录/验证码/JS 壳页返回明确缺口原因。
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.core.config import Settings
from app.services import crawl_verification_service
from app.services.mentor_sync import parsers
from app.services.mentor_sync.targets import host_allowed
from app.services.runtime_config_service import get_effective_settings

USER_AGENT = "YanTuAI-MentorSync/1.0"
ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int | None = None
    html: str = ""
    content_type: str = ""
    outcome: str = "ok"  # ok | skipped | failed | missing
    reason_code: str | None = None
    reason_message: str | None = None
    retryable: bool = False
    attempts: int = 0
    cached: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.outcome == "ok" and self.status_code is not None and 200 <= self.status_code < 300


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_playwright_available_cache: bool | None = None


def playwright_available() -> bool:
    """检测当前环境是否具备可用的 Playwright 浏览器（缺失时仅返回 False，不抛异常）。"""

    global _playwright_available_cache
    if _playwright_available_cache is not None:
        return _playwright_available_cache
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:  # noqa: BLE001
        _playwright_available_cache = False
        return False
    try:
        with sync_playwright() as playwright:  # type: ignore
            browser = playwright.chromium.launch(headless=True, timeout=5000)
            browser.close()
        _playwright_available_cache = True
        return True
    except Exception:  # noqa: BLE001
        _playwright_available_cache = False
        return False


def render_with_playwright(url: str, *, allowed_hosts: set[str], timeout_ms: int = 15000) -> str | None:
    """对白名单 JS 壳页做无登录、无 Cookie 的只读渲染；失败返回 None。"""

    if not host_allowed(url, allowed_hosts):
        return None
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    try:
        with sync_playwright() as playwright:  # type: ignore
            browser = playwright.chromium.launch(headless=True, timeout=timeout_ms)
            context = browser.new_context(user_agent=USER_AGENT)

            def _route(route, request):  # type: ignore
                if not host_allowed(request.url, allowed_hosts):
                    route.abort()
                else:
                    route.continue_()

            page = context.new_page()
            page.route("**/*", _route)
            page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            content = page.content()
            context.close()
            browser.close()
            return content
    except Exception:  # noqa: BLE001
        return None


class SafeFetcher:
    """带白名单、robots、限速、缓存与重试的只读 HTTP 抓取器。"""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        allowed_hosts: set[str] | None = None,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        cache_dir: str | Path | None = None,
        safety_check: Callable[[str], dict[str, Any]] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.settings = settings or get_effective_settings()
        from app.services.mentor_sync.targets import official_hosts

        self.allowed_hosts = allowed_hosts if allowed_hosts is not None else official_hosts(self.settings)
        self.user_agent = user_agent or str(getattr(self.settings, "mentor_sync_user_agent", "") or USER_AGENT)
        self.min_interval = max(1.0, float(getattr(self.settings, "mentor_sync_min_interval_seconds", 1.0) or 1.0))
        self.timeout = float(getattr(self.settings, "mentor_sync_timeout_seconds", 15.0) or 15.0)
        self.max_retries = max(0, min(4, int(getattr(self.settings, "mentor_sync_max_retries", 2) or 2)))
        self.sleep = sleep or time.sleep
        self.monotonic = monotonic or time.monotonic
        self._next_allowed: dict[str, float] = {}
        self._robots: dict[str, dict[str, Any]] = {}
        self._closed_client = client is None
        if client is not None:
            self.client = client
        else:
            timeout = httpx.Timeout(self.timeout, connect=min(10.0, self.timeout))
            self.client = httpx.Client(
                timeout=timeout,
                follow_redirects=False,
                transport=transport,
                headers={"User-Agent": self.user_agent},
            )
        self.safety_check = safety_check or crawl_verification_service.url_safety_check
        cache_raw = cache_dir if cache_dir is not None else getattr(self.settings, "mentor_sync_cache_dir", "") or ""
        self.cache_dir = Path(cache_raw).expanduser() if str(cache_raw).strip() else None
        self.cache_enabled = self.cache_dir is not None and bool(getattr(self.settings, "mentor_sync_cache_enabled", True))
        self.ttl_list_seconds = max(0, int(float(getattr(self.settings, "mentor_sync_cache_ttl_list_hours", 24) or 24) * 3600))
        self.ttl_profile_seconds = max(0, int(float(getattr(self.settings, "mentor_sync_cache_ttl_profile_hours", 168) or 168) * 3600))

    def close(self) -> None:
        if self._closed_client:
            try:
                self.client.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "SafeFetcher":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ---- 缓存 ----
    def _cache_path(self, url: str) -> Path | None:
        if not self.cache_enabled or self.cache_dir is None:
            return None
        key = hashlib.sha256(f"{url}|{self.user_agent}".encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.json"

    def _read_cache(self, url: str, kind: str) -> FetchResult | None:
        path = self._cache_path(url)
        if path is None or not path.is_file():
            return None
        ttl = self.ttl_profile_seconds if kind == "profile" else self.ttl_list_seconds
        if ttl <= 0:
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        fetched_at = float(data.get("fetched_at_ts") or 0)
        if time.time() - fetched_at > ttl:
            return None
        if data.get("url") != url:
            return None
        return FetchResult(
            url=url,
            final_url=str(data.get("final_url") or url),
            status_code=int(data.get("status_code") or 200),
            html=str(data.get("html") or ""),
            content_type=str(data.get("content_type") or "text/html"),
            outcome="ok",
            attempts=0,
            cached=True,
            headers=dict(data.get("headers") or {}),
        )

    def _write_cache(self, result: FetchResult, kind: str) -> None:
        path = self._cache_path(result.url)
        if path is None or not result.ok:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "url": result.url,
                "final_url": result.final_url,
                "status_code": result.status_code,
                "headers": result.headers,
                "fetched_at": _now_iso(),
                "fetched_at_ts": time.time(),
                "content_type": result.content_type,
                "kind": kind,
                "html": result.html,
            }
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    # ---- 限速与 robots ----
    def _wait_rate_limit(self, host: str, *, crawl_delay: float | None = None) -> None:
        interval = max(self.min_interval, float(crawl_delay or 0))
        now = self.monotonic()
        next_allowed = self._next_allowed.get(host, 0.0)
        wait = next_allowed - now
        if wait > 0:
            self.sleep(wait)
            now = self.monotonic()
        self._next_allowed[host] = now + interval

    def _load_robots(self, url: str) -> dict[str, Any]:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if host in self._robots:
            return self._robots[host]
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        info: dict[str, Any] = {
            "host": host,
            "status": 0,
            "disallow_all": False,
            "parser": None,
            "crawl_delay": 0.0,
            "error_reason": None,
            "error_message": None,
            "retryable": False,
        }
        self._wait_rate_limit(host)
        try:
            response = self.client.get(robots_url, headers={"User-Agent": self.user_agent})
            info["status"] = response.status_code
            if response.status_code in (401, 403):
                info["disallow_all"] = True
                info["error_reason"] = "robots_disallowed"
                info["error_message"] = "robots.txt 返回 401/403，按禁止抓取处理"
            elif response.status_code in (404, 410):
                info["parser"] = None
            elif response.status_code >= 500:
                info["error_reason"] = "robots_unavailable"
                info["error_message"] = "robots.txt 暂时不可用，本次跳过该站点"
                info["retryable"] = True
            else:
                body = response.text
                parser = RobotFileParser()
                parser.set_url(robots_url)
                parser.parse(body.splitlines())
                info["parser"] = parser
                delay_match = None
                import re

                delay_match = re.search(r"(?im)^\s*crawl-delay\s*:\s*([0-9.]+)", body)
                if delay_match:
                    try:
                        info["crawl_delay"] = min(60.0, float(delay_match.group(1)))
                    except ValueError:
                        info["crawl_delay"] = 0.0
        except httpx.TimeoutException:
            info["error_reason"] = "robots_unavailable"
            info["error_message"] = "robots.txt 请求超时，本次跳过该站点"
            info["retryable"] = True
        except Exception:  # noqa: BLE001
            info["error_reason"] = "robots_unavailable"
            info["error_message"] = "robots.txt 无法获取，本次跳过该站点"
            info["retryable"] = True
        self._robots[host] = info
        return info

    def _check_robots(self, url: str) -> FetchResult | None:
        info = self._load_robots(url)
        if info.get("disallow_all"):
            return FetchResult(
                url=url,
                final_url=url,
                outcome="skipped",
                reason_code="robots_disallowed",
                reason_message="robots.txt 禁止抓取或无法确认允许",
                retryable=False,
            )
        if info.get("error_reason"):
            return FetchResult(
                url=url,
                final_url=url,
                outcome="skipped",
                reason_code=str(info["error_reason"]),
                reason_message=str(info.get("error_message") or "robots.txt 不可用"),
                retryable=bool(info.get("retryable")),
            )
        parser: RobotFileParser | None = info.get("parser")
        if parser is not None and not parser.can_fetch(self.user_agent, url):
            return FetchResult(
                url=url,
                final_url=url,
                outcome="skipped",
                reason_code="robots_disallowed",
                reason_message="robots.txt 禁止抓取该路径",
                retryable=False,
            )
        return None

    def _crawl_delay(self, url: str) -> float:
        host = urlsplit(url).hostname or ""
        info = self._robots.get(host) or {}
        return float(info.get("crawl_delay") or 0.0)

    # ---- 单次请求 ----
    def _single_request(self, url: str) -> tuple[FetchResult | None, bool]:
        """发起一次只读 GET（不跟随重定向）；返回 (结果或 None, 是否可重试)。"""

        host = urlsplit(url).hostname or ""
        self._wait_rate_limit(host, crawl_delay=self._crawl_delay(url))
        try:
            response = self.client.get(url, headers={"User-Agent": self.user_agent})
        except httpx.TimeoutException:
            return None, True
        except httpx.HTTPError:
            return None, True
        except Exception:  # noqa: BLE001
            return None, True
        status = response.status_code
        headers = {key.lower(): value for key, value in response.headers.items()}
        if status in (301, 302, 303, 307, 308):
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="ok",
                headers=headers,
                reason_code="redirect",
            ), False
        if status in (401, 403):
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="skipped",
                reason_code="login_required",
                reason_message="页面要求登录或无权访问，未绕过",
                retryable=False,
                headers=headers,
            ), False
        if status == 429:
            retry_after = headers.get("retry-after")
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="skipped",
                reason_code="rate_limited",
                reason_message=f"目标站点限频（429{', Retry-After=' + retry_after if retry_after else ''}），本次停止该站点抓取",
                retryable=True,
                headers=headers,
            ), False
        if status >= 500:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="failed",
                reason_code="http_5xx",
                reason_message=f"目标站点返回服务端错误 {status}",
                retryable=True,
                headers=headers,
            ), True
        if 400 <= status < 500:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="failed",
                reason_code="http_4xx",
                reason_message=f"目标页面返回客户端错误 {status}",
                retryable=False,
                headers=headers,
            ), False
        content_type = (headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        body = response.content
        if len(body) > MAX_BODY_BYTES:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=status,
                outcome="skipped",
                reason_code="response_too_large",
                reason_message="页面响应体超过 2MB 上限，已跳过解析",
                retryable=False,
                headers=headers,
            ), False
        if not content_type and body[:4] == b"%PDF":
            content_type = "application/pdf"
        return FetchResult(
            url=url,
            final_url=url,
            status_code=status,
            outcome="ok",
            content_type=content_type or "text/html",
            headers=headers,
            html=parsers.decode_html(body),
        ), False

    def fetch(self, url: str, *, kind: str = "list") -> FetchResult:
        """抓取 URL：依次做白名单、URL 安全、robots、缓存、限速重试与重定向校验。"""

        url = str(url or "").strip()
        if not url:
            return FetchResult(url=url, final_url=url, outcome="skipped", reason_code="invalid_url", reason_message="链接为空")
        if not host_allowed(url, self.allowed_hosts):
            return FetchResult(
                url=url,
                final_url=url,
                outcome="skipped",
                reason_code="domain_not_whitelisted",
                reason_message="目标主机不在官方域名白名单内，未发起请求",
                retryable=False,
            )
        safety = self.safety_check(url)
        if not safety.get("passed"):
            detail = str(safety.get("detail") or "unsafe_url")
            return FetchResult(
                url=url,
                final_url=url,
                outcome="skipped",
                reason_code=detail,
                reason_message=str(safety.get("reason") or "链接未通过 URL 安全检查"),
                retryable=False,
            )
        cached = self._read_cache(url, kind)
        if cached is not None:
            return cached
        robots_block = self._check_robots(url)
        if robots_block is not None:
            return robots_block

        current_url = url
        redirects = 0
        attempts_total = 0
        while True:
            attempts = 0
            result: FetchResult | None = None
            retryable = False
            while attempts <= self.max_retries:
                attempts += 1
                attempts_total += 1
                result, retryable = self._single_request(current_url)
                if result is not None and result.reason_code == "redirect":
                    break
                if result is not None and result.outcome == "ok":
                    result.attempts = attempts_total
                    break
                if not retryable or attempts > self.max_retries:
                    break
                self.sleep(min(8.0, 2.0 ** attempts))
            if result is None:
                return FetchResult(
                    url=url,
                    final_url=current_url,
                    outcome="failed",
                    reason_code="timeout",
                    reason_message="目标页面请求失败或超时（已重试）",
                    retryable=True,
                    attempts=attempts_total,
                )
            if result.reason_code == "redirect":
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        status_code=result.status_code,
                        outcome="failed",
                        reason_code="too_many_redirects",
                        reason_message="重定向次数过多",
                        retryable=False,
                        attempts=attempts_total,
                    )
                location = result.headers.get("location")
                if not location:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        status_code=result.status_code,
                        outcome="failed",
                        reason_code="redirect_error",
                        reason_message="重定向缺少位置信息",
                        retryable=False,
                        attempts=attempts_total,
                    )
                target = urljoin(current_url, location)
                if not host_allowed(target, self.allowed_hosts):
                    return FetchResult(
                        url=url,
                        final_url=target,
                        status_code=result.status_code,
                        outcome="skipped",
                        reason_code="cross_host_redirect",
                        reason_message="重定向目标主机不在官方域名白名单内，已拒绝跟随",
                        retryable=False,
                        attempts=attempts_total,
                    )
                current_url = target
                continue
            result.url = url
            result.final_url = current_url
            result.attempts = attempts_total
            if result.reason_code in {"http_5xx", "timeout", "network_error"} and retryable:
                result.outcome = "failed"
            if result.outcome == "ok":
                content_type = result.content_type
                # 读取并校验响应体在 _single_request 中已完成；此处补充类型/大小检查在后续请求封装处理
                if content_type and content_type not in ALLOWED_CONTENT_TYPES:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        status_code=result.status_code,
                        outcome="skipped",
                        reason_code="unsupported_content_type",
                        reason_message="页面内容类型不在支持范围（仅 HTML/纯文本）",
                        retryable=False,
                        attempts=attempts_total,
                    )
                self._write_cache(result, kind)
            # 解析页面阻塞标记（登录/验证码/JS 壳）
            if result.ok and result.html:
                parsed = parsers.parse_html(result.html)
                if parsed.block_reason and parsed.block_reason in {"login_required", "captcha_required", "js_required"}:
                    result.outcome = "skipped"
                    result.reason_code = parsed.block_reason
                    result.reason_message = parsed.block_message or "页面要求登录或验证码"
                    result.retryable = False
            return result
