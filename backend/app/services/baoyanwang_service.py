"""保研网账号同步适配服务（`http://pc.baoyanwang.com.cn/`）。

职责与安全边界：
- 凭证仅通过环境变量或独立未跟踪配置文件（`BAOYANWANG_CONFIG_FILE`，建议权限 600）注入，
  读取后只在内存与请求头/Cookie 中使用，绝不写入数据库、日志、同步记录或接口响应；
- 遵循站点正常 HTTP 流程：Cookie 优先；仅当站点登录页不含验证码/人机校验且配置了账号密码时，
  才以普通表单提交一次账号密码；出现任何验证码、人机校验、限频或权限提示立即停止并返回明确错误码，
  不绕过站点验证或权限限制；
- 页面结构依赖站点实际页面：解析器要求存在可识别的更新列表链接；结构缺失时返回 `page_structure_changed`，
  由同步编排保留旧数据并提示人工更新或人工录入；
- 适配器可注入（`HttpBaoyanwangAdapter` 支持 httpx `transport` 替身；测试可提供自定义适配器），
  自动化测试不访问真实站点。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse
from uuid import uuid4

import httpx

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.services import contact_service
from app.services.credential_service import redact_sensitive

# 错误码 -> (是否可重试, 面向管理员/用户的人工处理提示)
ERROR_HINTS: dict[str, tuple[bool, str]] = {
    "credential_missing": (
        False,
        "尚未配置保研网账号或 Cookie：请在服务器 .env 设置 BAOYANWANG_COOKIE 或 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD，"
        "或通过 BAOYANWANG_CONFIG_FILE（权限 600）指定未跟踪凭证文件后重试",
    ),
    "invalid_credentials": (
        False,
        "保研网账号或密码错误：请核对服务器 .env 中的 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD 后重试，旧数据已保留",
    ),
    "login_expired": (
        True,
        "保研网登录状态已失效：请在浏览器人工登录后更新 BAOYANWANG_COOKIE（或账号密码）配置并重试，旧数据已保留",
    ),
    "captcha_required": (
        False,
        "保研网站点要求验证码/人机验证：本系统不会绕过验证，请在浏览器人工登录后获取有效 Cookie 写入配置后重试，旧数据已保留",
    ),
    "rate_limited": (
        True,
        "保研网接口触发限频：请稍后重试，并适当延长同步间隔，旧数据已保留",
    ),
    "page_structure_changed": (
        False,
        "保研网页面结构变化或关键内容缺失：请人工核对站点页面后更新解析器，或在运营控制台人工录入更新条目，旧数据已保留",
    ),
    "network_error": (True, "无法连接保研网：请检查服务器网络后重试，旧数据已保留"),
    "timeout": (True, "保研网请求超时：请稍后重试，旧数据已保留"),
    "parse_error": (False, "保研网返回内容无法解析：请人工核对站点并手工录入，旧数据已保留"),
    "invalid_url": (False, "保研网站点地址配置无效：请检查 BAOYANWANG_BASE_URL"),
    "insecure_transport": (
        False,
        "为避免账号密码经明文 HTTP 传输，默认禁止在非 HTTPS 站点自动提交账号密码；"
        "如确认保研网仅支持 HTTP 且接受传输风险，可显式设置 BAOYANWANG_ALLOW_INSECURE_LOGIN=true，或人工登录后通过 BAOYANWANG_COOKIE 注入有效 Cookie",
    ),
}

_CAPTCHA_MARKERS = ("验证码", "人机验证", "滑动验证", "滑动拼图", "captcha", "geetest", "recaptcha", "验证您的身份")
_LOGIN_MARKERS = ("请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录", "请重新登录")
_RATE_LIMIT_MARKERS = ("请求过于频繁", "操作过于频繁", "访问频繁", "频率限制", "too many requests")
_DATE_RE = re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})")
_LINK_DATE_RE = re.compile(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}")

# 保研网 PC 前端公开请求签名常量（不是用户账号密码）
_BAOYANWANG_API_SIGN_SECRET = "e3fa66d113ae5dd8f291e10209e57bcf"


class BaoyanwangError(Exception):
    """保研网同步统一异常：包含错误码、安全中文消息、可重试性与人工处理提示（不含凭证）。"""

    def __init__(self, code: str, message: str | None = None, retryable: bool | None = None, hint: str | None = None):
        default_retryable, default_hint = ERROR_HINTS.get(code, (False, "请检查保研网同步配置后重试"))
        self.code = code
        self.message = message or default_hint
        self.retryable = default_retryable if retryable is None else retryable
        self.hint = hint or default_hint
        super().__init__(self.message)


class BaoyanwangAdapter(Protocol):
    """保研网适配器协议：同步服务只依赖 `fetch_updates`，便于用测试替身替换真实 HTTP 实现。"""

    def fetch_updates(
        self, credentials: dict[str, str], since: datetime | None = None, max_items: int = 50
    ) -> dict[str, Any]:
        """拉取更新列表，返回 `{items, skipped, warnings}`。"""
        ...


class _AnchorCollector(HTMLParser):
    """轻量 HTML 解析器：提取 `<a href>` 文本与所在列表项 `<li>/<div>` 上下文中的日期信息。"""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[dict[str, str]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []
        # 容器栈：记录每个列表项开始时的 anchor 下标与文本片段，便于在条目闭合时回填上下文（含链接之后的日期）
        self._stack: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "a":
            self._current_href = attr_map.get("href")
            self._current_text = []
        elif tag in ("li", "article", "tr", "section"):
            self._stack.append({"anchor_start": len(self.anchors), "items": []})

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current_href is not None:
            text = "".join(self._current_text).strip()
            if text:
                self.anchors.append(
                    {
                        "href": self._current_href,
                        "text": text,
                        "context": "",
                    }
                )
            self._current_href = None
            self._current_text = []
        elif tag in ("li", "article", "tr", "section") and self._stack:
            frame = self._stack.pop()
            context = " ".join(str(part) for part in frame["items"])[-400:]
            for anchor in self.anchors[int(frame["anchor_start"]) :]:
                if not anchor["context"]:
                    anchor["context"] = context

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._current_text.append(data)
        if self._stack:
            self._stack[-1]["items"].append(data)
            # 外层容器同样累积文本，避免嵌套标签丢失日期上下文
            for frame in self._stack[:-1]:
                frame["items"].append(data)


def _detect_page_state(html: str, final_url: str = "", status_code: int = 200) -> None:
    """检测响应是否触发验证码、限频、登录失效等站点限制；命中时抛出对应错误，绝不尝试绕过。"""

    lowered = (html or "").lower()
    if status_code == 429 or any(marker.lower() in lowered for marker in _RATE_LIMIT_MARKERS):
        raise BaoyanwangError("rate_limited")
    if any(marker.lower() in lowered for marker in _CAPTCHA_MARKERS):
        raise BaoyanwangError("captcha_required")
    parsed = urlparse(final_url or "")
    if status_code in (401, 403) or "login" in parsed.path.lower() or any(m in html for m in _LOGIN_MARKERS):
        raise BaoyanwangError("login_expired")


def _parse_update_links(html: str, base_url: str, max_items: int) -> tuple[list[dict[str, Any]], int]:
    """从更新列表页面解析条目（标题、链接、日期、摘要），结构不具备时抛 `page_structure_changed`。"""

    collector = _AnchorCollector()
    try:
        collector.feed(html or "")
    except Exception as exc:  # noqa: BLE001
        raise BaoyanwangError("parse_error", "保研网页面解析失败") from exc

    items: list[dict[str, Any]] = []
    skipped = 0
    seen: set[str] = set()
    for anchor in collector.anchors:
        href = (anchor.get("href") or "").strip()
        title = (anchor.get("text") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        if len(title) < 6:
            skipped += 1
            continue
        absolute = urljoin(base_url, href)
        if not absolute.startswith(("http://", "https://")):
            skipped += 1
            continue
        if absolute.rstrip("/") == base_url.rstrip("/"):
            continue
        if absolute in seen:
            continue
        context = anchor.get("context") or ""
        date_match = _LINK_DATE_RE.search(context)
        updated_at = date_match.group(0) if date_match else None
        year_match = _DATE_RE.search(updated_at or "")
        applicable_year = int(year_match.group(1)) if year_match else None
        if applicable_year is not None and not 2000 <= applicable_year <= 2100:
            applicable_year = None
        external_id = "byw:" + hashlib.sha1(absolute.encode("utf-8")).hexdigest()[:32]
        summary_text = re.sub(r"\s+", " ", context).strip()
        if title in summary_text:
            summary_text = summary_text.replace(title, "", 1).strip()
        items.append(
            {
                "external_id": external_id,
                "title": title[:200],
                "url": absolute,
                "summary": contact_service.mask_text(summary_text[:500]) if summary_text else "",
                "updated_at": updated_at,
                "applicable_year": applicable_year,
            }
        )
        seen.add(absolute)
        if len(items) >= max_items:
            break

    if not items:
        raise BaoyanwangError("page_structure_changed")
    return items, skipped



def _extract_api_token_from_cookie(cookie: str) -> str | None:
    """从浏览器 Cookie 中提取前端使用的 `baoyan-token`。"""
    for part in (cookie or "").split(";"):
        key, sep, value = part.partition("=")
        if sep and key.strip().lower() in {"baoyan-token", "baoyan_token"} and value.strip():
            return value.strip()
    return None


def _api_auth_headers(token: str | None = None) -> dict[str, str]:
    """构造保研网 PC 前端同款请求头：随机 nonce + MD5 签名 + 可选登录 token。"""
    nonce = f"{uuid4()}-{int(time.time() * 1000)}"
    signature = hashlib.md5(
        f"nonce={nonce}&secret={_BAOYANWANG_API_SIGN_SECRET}".encode("utf-8")
    ).hexdigest()
    headers = {
        "User-Agent": "YanTuAI-Sync/1.0",
        "X-Auth-Nonce": nonce,
        "X-Auth-Sign": signature,
        "X-Auth-Device": "web",
    }
    if token:
        headers["X-Auth-Key"] = token
    return headers


def _strip_html(value: Any) -> str:
    """把接口中的 HTML 片段转为单行纯文本。"""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(value or ""))).strip()


def _api_summary(row: dict[str, Any]) -> str:
    """从保研网文章 JSON 中提取不泄露敏感信息的摘要。"""
    parts: list[str] = []
    raw_content = row.get("content")
    if isinstance(raw_content, str) and raw_content.strip():
        candidate = raw_content.strip()
        if candidate.startswith(("{", "[")):
            try:
                parsed = json.loads(candidate)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                for key in ("p", "summary", "description", "text", "content"):
                    value = parsed.get(key)
                    if isinstance(value, str) and value.strip():
                        parts.append(_strip_html(value))
                        break
            elif isinstance(parsed, list):
                quill_parts: list[str] = []
                for item in parsed[:80]:
                    if not isinstance(item, dict):
                        continue
                    insert = item.get("insert")
                    if isinstance(insert, str):
                        quill_parts.append(insert)
                    elif isinstance(insert, dict):
                        for key in ("p", "text", "content"):
                            if isinstance(insert.get(key), str):
                                quill_parts.append(insert[key])
                                break
                preview = _strip_html(" ".join(quill_parts))
                if preview:
                    parts.append(preview)
        else:
            parts.append(_strip_html(candidate))
    for key in ("description", "sub_title", "college", "academy", "academy_major", "major", "tags", "organizer"):
        value = row.get(key)
        if isinstance(value, str) and value.strip() and value.strip() not in parts:
            parts.append(value.strip())
    start = str(row.get("sign_up_start") or "").strip()
    end = str(row.get("sign_up_end") or "").strip()
    if start or end:
        parts.append(f"报名时间：{start or '待定'} 至 {end or '待定'}")
    summary = "；".join(parts)
    return (contact_service.mask_text(summary) or "")[:500]


class HttpBaoyanwangAdapter:
    """基于 httpx 的真实保研网适配器（只按站点正常 HTTP 流程，支持注入替身用于测试）。"""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._own_client = client is None
        self.client = client or httpx.Client(
            timeout=self.settings.baoyanwang_timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        """关闭内部创建的 HTTP 客户端。"""

        if self._own_client:
            self.client.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """执行请求并将网络/超时错误映射为统一错误码。

        禁止自动跟随跨主机重定向：仅允许最多 3 次同 scheme + 同 host 跳转，
        避免 Cookie/凭证头被带到其它主机；跨主机重定向直接中止并返回 network_error。
        """

        current_method = method
        current_url = url
        current_kwargs = dict(kwargs)
        try:
            for _ in range(4):
                response = self.client.request(
                    current_method,
                    current_url,
                    follow_redirects=False,
                    **current_kwargs,
                )
                if response.status_code not in (301, 302, 303, 307, 308):
                    return response
                location = response.headers.get("location")
                if not location:
                    return response
                target = urljoin(current_url, location)
                origin = urlparse(current_url)
                target_parsed = urlparse(target)
                if (
                    target_parsed.scheme != origin.scheme
                    or target_parsed.netloc != origin.netloc
                ):
                    raise BaoyanwangError("network_error", "检测到跨主机重定向，已中止请求以避免凭证泄露")
                if response.status_code == 303 or (
                    response.status_code in (301, 302) and current_method not in ("GET", "HEAD")
                ):
                    current_method = "GET"
                    current_kwargs.pop("data", None)
                    current_kwargs.pop("content", None)
                current_url = target
            raise BaoyanwangError("network_error", "重定向次数过多，已中止请求")
        except httpx.TimeoutException as exc:
            raise BaoyanwangError("timeout") from exc
        except httpx.RequestError as exc:
            raise BaoyanwangError("network_error") from exc

    def _api_base_url(self) -> str:
        """返回并校验保研网 PC 前端使用的 API 根地址。"""
        raw = (self.settings.baoyanwang_api_base_url or "").strip()
        if not raw:
            return ""
        parsed = urlparse(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise BaoyanwangError("invalid_url", "保研网 API 地址配置无效")
        return raw.rstrip("/") + "/"

    def _login_api_with_password(self, username: str, password: str) -> str:
        """通过保研网 PC 前端同款 `/api/v1/u/auth` 接口换取登录 token。"""
        api_base = self._api_base_url()
        if not api_base:
            raise BaoyanwangError("page_structure_changed", "未配置保研网 API 地址")
        resp = self._request(
            "POST",
            urljoin(api_base, "u/auth"),
            data={"phone": username, "password": password},
            headers=_api_auth_headers(),
        )
        if resp.status_code == 429:
            raise BaoyanwangError("rate_limited")
        if resp.status_code in (401, 403):
            raise BaoyanwangError("invalid_credentials")
        if resp.status_code >= 500:
            raise BaoyanwangError("network_error")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise BaoyanwangError("parse_error", "保研网登录接口返回内容无法解析") from exc
        if not isinstance(data, dict):
            raise BaoyanwangError("parse_error", "保研网登录接口返回结构异常")
        if not data.get("success"):
            error_text = str(data.get("errors") or data.get("message") or "")
            lowered = error_text.lower()
            if data.get("code") in (401, 403) or any(
                marker in lowered for marker in ("密码", "账号", "手机号", "password", "phone")
            ):
                raise BaoyanwangError("invalid_credentials")
            if data.get("code") == 429 or any(marker.lower() in lowered for marker in _RATE_LIMIT_MARKERS):
                raise BaoyanwangError("rate_limited")
            if any(marker.lower() in lowered for marker in _CAPTCHA_MARKERS):
                raise BaoyanwangError("captcha_required")
            raise BaoyanwangError("login_expired")
        token = data.get("result")
        if not isinstance(token, str) or not token.strip():
            raise BaoyanwangError("login_expired", "保研网登录接口未返回有效 token")
        return token.strip()

    def _fetch_updates_api(self, token: str, base_url: str, max_items: int) -> dict[str, Any]:
        """通过保研网 PC 前端同款 `/api/v1/articles` 接口拉取公开更新列表。"""
        api_base = self._api_base_url()
        if not api_base:
            raise BaoyanwangError("page_structure_changed", "未配置保研网 API 地址")
        item_limit = max(1, int(max_items or 50))
        items: list[dict[str, Any]] = []
        skipped = 0
        page = 1
        while len(items) < item_limit and page <= 200:
            if page > 1:
                time.sleep(1.0)
            size = min(100, item_limit - len(items))
            resp = self._request(
                "GET",
                urljoin(api_base, "articles"),
                params={"page": page, "size": size, "all": 1, "category": "保研信息"},
                headers=_api_auth_headers(token),
            )
            if resp.status_code == 429:
                raise BaoyanwangError("rate_limited")
            if resp.status_code in (401, 403):
                raise BaoyanwangError("login_expired")
            if resp.status_code >= 500:
                raise BaoyanwangError("network_error")
            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise BaoyanwangError("parse_error", "保研网文章接口返回内容无法解析") from exc
            if not isinstance(data, dict) or not data.get("success"):
                raise BaoyanwangError("page_structure_changed", "保研网文章接口返回失败")
            result = data.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("content"), list):
                raise BaoyanwangError("page_structure_changed", "保研网文章接口未返回列表")
            rows = result.get("content") or []
            if not rows:
                break
            for row in rows:
                if len(items) >= item_limit:
                    break
                if not isinstance(row, dict):
                    skipped += 1
                    continue
                title = _strip_html(row.get("title") or row.get("sub_title") or "")[:200]
                if not title:
                    skipped += 1
                    continue
                article_id = row.get("id")
                if article_id is not None:
                    url = urljoin(base_url.rstrip("/") + "/", f"articles/{article_id}")
                else:
                    url = _strip_html(row.get("office_url") or "")
                if not url.startswith(("http://", "https://")):
                    skipped += 1
                    continue
                updated_value = row.get("updated_time") or row.get("updated_at") or row.get("created_at")
                updated_at = str(updated_value).strip()[:64] if updated_value else None
                raw_year_value = row.get("year")
                try:
                    raw_year = int(raw_year_value) if raw_year_value is not None else None
                except (TypeError, ValueError):
                    raw_year = None
                year: int | None = raw_year if raw_year is not None and 2000 <= raw_year <= 2100 else None
                # 站点 year 有效时优先使用；否则依次从标题/更新时间中提取年份。
                if year is None:
                    for year_text in (title, updated_at or ""):
                        match = re.search(r"(20\d{2})", str(year_text))
                        if match and 2000 <= int(match.group(1)) <= 2100:
                            year = int(match.group(1))
                            break
                external_id = (
                    "byw:" + str(article_id)
                    if article_id is not None
                    else "byw:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:32]
                )
                extra_fields: dict[str, Any] = {}
                # 站点字段语义：college=学校，academy=学院/系所；用明确的 byw_school/byw_academy 保存，
                # 避免与旧版把学校放入 byw_college 的兼容字段混淆。
                field_map = (
                    ("category", "category"), ("college", "school"), ("college_level", "college_level"),
                    ("academy", "academy"), ("major", "major"), ("academy_major", "academy_major"),
                    ("province", "province"), ("level", "level"), ("tags", "tags"), ("organizer", "organizer"),
                    ("subject", "subject"), ("sign_up_start", "sign_up_start"), ("sign_up_end", "sign_up_end"),
                    ("start_time", "start_time"), ("end_time", "end_time"), ("office_url", "office_url"),
                    ("sign_up_url", "sign_up_url"),
                )
                for source_key, target_key in field_map:
                    value = row.get(source_key)
                    if isinstance(value, (str, int, float, bool)) and str(value).strip():
                        extra_fields[f"byw_{target_key}"] = (
                            contact_service.mask_text(str(value)) or ""
                        )[:256]
                # 兼容旧调用方/旧缓存读取 byw_college（历史含义曾为学校名），新代码优先读取 byw_school。
                if "byw_school" in extra_fields:
                    extra_fields.setdefault("byw_college", extra_fields["byw_school"])
                items.append({
                    "external_id": external_id,
                    "title": title,
                    "url": url,
                    "summary": _api_summary(row),
                    "updated_at": updated_at,
                    "applicable_year": year,
                    "extra_fields": extra_fields,
                })
            if len(rows) < size:
                break
            page += 1
        return {"items": items, "skipped": skipped, "warnings": []}

    def _login_with_password_form(self, base_url: str, username: str, password: str) -> dict[str, str]:
        """尝试普通表单登录：发现验证码/人机校验立即停止，不绕过；仅返回用于后续请求的 Cookie 头。

        注意：该流程需要目标站点登录表单不含验证码；若站点页面结构不符合预期则抛
        `captcha_required` / `page_structure_changed`，由管理员改为人工登录后注入 Cookie。
        """

        login_url = urljoin(base_url, "login")
        resp = self._request("GET", login_url, headers={"User-Agent": "YanTuAI-Sync/1.0"})
        html = resp.text or ""
        if resp.status_code == 404:
            raise BaoyanwangError("page_structure_changed", "未找到保研网登录页，请改用人工登录 Cookie")
        _detect_page_state(html, str(resp.url), resp.status_code)
        lowered = html.lower()
        if 'type="password"' not in lowered and "type='password'" not in lowered:
            raise BaoyanwangError("page_structure_changed", "保研网登录页未发现账号密码表单，请改用人工登录 Cookie")
        form_action = "/login"
        action_match = re.search(r"<form[^>]+action=[\"']([^\"']+)[\"']", html, re.IGNORECASE)
        if action_match:
            form_action = action_match.group(1)
        post_url = urljoin(base_url, form_action)
        post_resp = self._request(
            "POST",
            post_url,
            data={"username": username, "password": password},
            headers={"User-Agent": "YanTuAI-Sync/1.0"},
        )
        _detect_page_state(post_resp.text or "", str(post_resp.url), post_resp.status_code)
        cookie_header = "; ".join(f"{k}={v}" for k, v in self.client.cookies.items())
        if not cookie_header:
            raise BaoyanwangError("login_expired", "保研网登录未返回有效会话 Cookie，请改用人工登录 Cookie")
        return {"Cookie": cookie_header, "User-Agent": "YanTuAI-Sync/1.0"}

    def fetch_updates(
        self, credentials: dict[str, str], since: datetime | None = None, max_items: int = 50
    ) -> dict[str, Any]:
        """拉取保研网更新列表；账号密码走官方前端 API，Cookie 无 token 时保留 HTML 解析兼容。"""
        base_url = (self.settings.baoyanwang_base_url or "").strip()
        parsed_base = urlparse(base_url)
        if parsed_base.scheme not in {"http", "https"} or not parsed_base.hostname:
            raise BaoyanwangError("invalid_url")
        cookie = (credentials.get("cookie") or "").strip()
        username = (credentials.get("username") or "").strip()
        password = (credentials.get("password") or "").strip()
        if not cookie and not (username and password):
            raise BaoyanwangError("credential_missing")

        api_base = self._api_base_url()
        if cookie:
            api_token = _extract_api_token_from_cookie(cookie)
            if api_token:
                return self._fetch_updates_api(api_token, base_url, max_items)
            headers = {"Cookie": cookie, "User-Agent": "YanTuAI-Sync/1.0"}
        else:
            api_insecure = bool(api_base) and urlparse(api_base).scheme != "https"
            if (parsed_base.scheme != "https" or api_insecure) and not self.settings.baoyanwang_allow_insecure_login:
                raise BaoyanwangError("insecure_transport")
            if api_base:
                token = self._login_api_with_password(username, password)
                return self._fetch_updates_api(token, base_url, max_items)
            headers = self._login_with_password_form(base_url, username, password)

        last_error: BaoyanwangError | None = None
        for path in ("news", "notice", ""):
            url = base_url if not path else urljoin(base_url.rstrip("/") + "/", path)
            resp = self._request("GET", url, headers=headers)
            if resp.status_code == 404:
                last_error = BaoyanwangError("page_structure_changed", "保研网更新列表页不存在（404）")
                continue
            try:
                _detect_page_state(resp.text or "", str(resp.url), resp.status_code)
                items, skipped = _parse_update_links(resp.text or "", base_url, max_items)
                return {"items": items, "skipped": skipped, "warnings": []}
            except BaoyanwangError as exc:
                last_error = exc
                if exc.code in {"captcha_required", "rate_limited", "login_expired"}:
                    raise
                continue
        if last_error is not None:
            raise last_error
        raise BaoyanwangError("page_structure_changed")


def normalize_update_item(item: dict[str, Any], source: Any, fetched_at: datetime) -> dict[str, Any]:
    """将保研网抓取条目归一为 KnowledgeEntry 字段字典（含来源/同步时间/适用年份/可信度）。"""

    title = str(item.get("title") or "").strip() or "保研网更新"
    summary = redact_sensitive(str(item.get("summary") or "")) or ""
    url = str(item.get("url") or "").strip() or None
    updated_at = item.get("updated_at")
    year = item.get("applicable_year")
    if year is None and updated_at:
        match = _DATE_RE.search(str(updated_at))
        if match:
            year = int(match.group(1))
    missing: list[str] = []
    if not summary:
        missing.append("summary")
    if year is None:
        missing.append("applicable_year")
    source_name = getattr(source, "name", "") or "保研网"
    credibility = getattr(source, "default_credibility", None) or "pending_verification"
    confidence_note = f"来自{source_name}账号同步，未逐条人工核验；来源链接：{url or getattr(source, 'url', '')}"
    extra = item.get("extra_fields") if isinstance(item.get("extra_fields"), dict) else {}
    school = str(extra.get("byw_school") or extra.get("byw_university") or "").strip() or None
    college = str(extra.get("byw_academy") or "").strip() or None
    return {
        "external_id": str(item.get("external_id") or ("byw:" + hashlib.sha1((url or title).encode("utf-8")).hexdigest()[:32])),
        "entry_type": "baoyanwang_update",
        "title": title[:256],
        "summary": summary[:1000],
        "content": summary or None,
        "school": school,
        "college": college,
        "teacher": None,
        "research_directions": [],
        "assessment_result": None,
        "contact_info": None,
        "notes": None,
        "reputation": None,
        "discovery_channel": "保研网",
        "extra_fields": {
            str(key)[:64]: (contact_service.mask_text(str(value)) or "")[:256]
            if isinstance(value, str)
            else value
            for key, value in (item.get("extra_fields") or {}).items()
            if isinstance(key, str) and isinstance(value, (str, int, float, bool))
        },
        "missing_fields": missing,
        "source_url": url,
        "source_name": source_name,
        "applicable_year": year if year is not None and 2000 <= int(year) <= 2100 else None,
        "source_updated_at": str(updated_at)[:64] if updated_at else None,
        "fetched_at": fetched_at.isoformat(),
        "credibility": credibility,
        "confidence_note": confidence_note,
        "tags": ["保研网"],
    }
