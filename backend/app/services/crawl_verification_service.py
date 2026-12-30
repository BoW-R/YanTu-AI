"""抓取候选链接四类核验：URL 安全（SSRF）、官方域名、可访问性、内容匹配。

只有四项全部通过才允许公开；任何未通过候选给出中文原因且不写入公开表。
全部外部请求通过 httpx 客户端发起（测试可替换 `_get_http_client` / `_resolve_host_ips` 注入替身），
不提交任何账号密码、不绕过登录与验证码。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.crawl.verify")

POLICY_KEYWORDS = (
    "推免",
    "保研",
    "推荐免试",
    "免试攻读",
    "接收推免",
    "预推免",
    "推免生",
    "夏令营",
)
_LOGIN_MARKERS = ("请先登录", "请登录后", "登录后查看", "登录已过期", "账号未登录", "请重新登录")
_CAPTCHA_MARKERS = ("验证码", "人机验证", "滑动验证", "captcha", "geetest", "recaptcha")
_ALLOWED_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/pdf",
)
_MAX_BODY_BYTES = 2 * 1024 * 1024
_MAX_EXCERPT = 8000
_MAX_REDIRECTS = 3
_DEFAULT_MIN_DOMAIN_WHITELIST = {
    "schema_version": 1,
    "updated_at": "2026-12-19",
    "domains": [
        {"host": "baoyanwang.com.cn", "type": "baoyanwang", "include_subdomains": True},
        {"host": "suda.edu.cn", "type": "suda", "include_subdomains": True},
    ],
    "college_sites": [],
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_host_ips(host: str) -> list[str]:
    """解析主机名全部地址（测试可 monkeypatch）。"""

    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in ips:
            ips.append(addr)
    return ips


def is_public_ip(ip_text: str) -> bool:
    """判断地址是否为公网可路由地址。"""

    from app.services.llm_usage_service import is_public_address

    return is_public_address(ip_text)


def normalize_host(host: str | None) -> str:
    """主机名小写、去尾点并做 IDNA 归一；非法返回空串。"""

    raw = str(host or "").strip().rstrip(".").lower()
    if not raw:
        return ""
    try:
        return raw.encode("idna").decode("ascii")
    except UnicodeError:
        return raw


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _official_domains_path(settings: Settings | None) -> Path:
    raw = str(getattr(settings, "crawl_official_domains_file", "./data/knowledge/official_domains.json") or "")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        cwd_candidate = Path.cwd() / path
        repo_candidate = Path(__file__).resolve().parents[3] / path
        if cwd_candidate.is_file():
            return cwd_candidate
        if repo_candidate.is_file():
            return repo_candidate
    return path


def load_official_domains(settings: Settings | None = None) -> dict[str, Any]:
    """读取官方域名白名单；文件缺失时返回内置最小白名单（baoyanwang.com.cn / suda.edu.cn）。"""

    settings = settings or get_effective_settings()
    path = _official_domains_path(settings)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("domains"), list):
            return data
    except (OSError, ValueError):
        logger.warning("官方域名白名单文件缺失或无法解析，使用内置最小白名单")
    return dict(_DEFAULT_DOMAIN_WHITELIST)


def _parse_college_sites_override(settings: Settings) -> list[dict[str, str]]:
    raw = str(getattr(settings, "crawl_suda_college_sites", "") or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    result: list[dict[str, str]] = []
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict) and item.get("url"):
                result.append({"name": str(item.get("name") or "").strip(), "url": str(item["url"]).strip()})
    return result


def get_college_sites(settings: Settings | None = None) -> list[dict[str, str]]:
    """合并白名单文件与运行配置中的苏大各学院官网入口（按 host 去重，配置覆盖同名 host）。"""

    settings = settings or get_effective_settings()
    data = load_official_domains(settings)
    sites: list[dict[str, str]] = []
    seen: dict[str, int] = {}
    for item in data.get("college_sites") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        url = str(item.get("url")).strip()
        host = normalize_host(urlparse(url).hostname)
        name = str(item.get("name") or host or "苏州大学学院官网").strip()
        seen[host] = len(sites)
        sites.append({"name": name, "url": url, "host": host})
    for item in _parse_college_sites_override(settings):
        url = str(item.get("url")).strip()
        host = normalize_host(urlparse(url).hostname)
        if not host:
            continue
        entry = {"name": str(item.get("name") or host).strip(), "url": url, "host": host}
        if host in seen:
            sites[seen[host]] = entry
        else:
            seen[host] = len(sites)
            sites.append(entry)
    return sites


def build_whitelist(settings: Settings | None = None) -> dict[str, Any]:
    """构造域名白名单：基础 domains + 学院入口 host + 运行配置学院入口 host。"""

    settings = settings or get_effective_settings()
    data = load_official_domains(settings)
    domains: list[dict[str, Any]] = []
    by_type: dict[str, list[str]] = {"baoyanwang": [], "suda": [], "suda_college": []}
    for item in data.get("domains") or []:
        if not isinstance(item, dict) or not item.get("host"):
            continue
        host = normalize_host(item.get("host"))
        kind = str(item.get("type") or "suda")
        domains.append({"host": host, "type": kind, "include_subdomains": bool(item.get("include_subdomains", True))})
        if kind in by_type:
            by_type[kind].append(host)
    colleges = get_college_sites(settings)
    for site in colleges:
        host = normalize_host(site.get("host") or urlparse(site["url"]).hostname)
        if not host:
            continue
        if host not in by_type["suda_college"]:
            by_type["suda_college"].append(host)
        domains.append({"host": host, "type": "suda_college", "include_subdomains": True})
    return {"domains": domains, "by_type": by_type, "college_sites": colleges}


def host_matches_domain(host: str, domain: str) -> bool:
    """严格后缀匹配：host 等于 domain 或以 `.domain` 结尾；IP 字面量一律不匹配。"""

    h = normalize_host(host)
    d = normalize_host(domain)
    if not h or not d or _is_ip_literal(h):
        return False
    return h == d or h.endswith("." + d)


def host_in_whitelist(host: str, whitelist: dict[str, Any]) -> bool:
    h = normalize_host(host)
    if not h or _is_ip_literal(h):
        return False
    return any(host_matches_domain(h, item["host"]) for item in whitelist.get("domains", []))


def basic_url_safety(url: str) -> dict[str, Any]:
    """URL 语法与主机字面量安全检查（不做 DNS 解析，用于手动新增时的初步校验）。"""

    checked_at = _now_iso()
    text = str(url or "").strip()
    if not text or len(text) > 512:
        return {"passed": False, "reason": "链接为空或超过 512 字符", "detail": "invalid_url", "checked_at": checked_at}
    if any(ord(ch) < 32 or ch.isspace() for ch in text) or "\\" in text:
        return {"passed": False, "reason": "链接包含非法字符", "detail": "invalid_url", "checked_at": checked_at}
    try:
        parsed = urlparse(text)
    except ValueError:
        return {"passed": False, "reason": "链接无法解析", "detail": "invalid_url", "checked_at": checked_at}
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return {"passed": False, "reason": "仅允许 http/https 链接", "detail": "invalid_url", "checked_at": checked_at}
    if parsed.username or parsed.password:
        return {"passed": False, "reason": "链接不允许包含认证信息", "detail": "invalid_url", "checked_at": checked_at}
    host = normalize_host(parsed.hostname)
    if not host:
        return {"passed": False, "reason": "主机名不合法", "detail": "invalid_url", "checked_at": checked_at}
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        return {"passed": False, "reason": "不允许访问本机或内部主机", "detail": "blocked_host", "checked_at": checked_at}
    if _is_ip_literal(host):
        if not is_public_ip(host.strip("[]")):
            return {"passed": False, "reason": "不允许访问私网或保留 IP 地址", "detail": "blocked_host", "checked_at": checked_at}
    return {"passed": True, "reason": "链接格式与主机安全", "detail": "ok", "checked_at": checked_at, "url": text}


def url_safety_check(url: str) -> dict[str, Any]:
    """URL 安全核验：语法 + 主机字面量 + DNS 解析全部地址公网校验（SSRF 防护）。"""

    basic = basic_url_safety(url)
    if not basic["passed"]:
        return basic
    checked_at = basic["checked_at"]
    host = normalize_host(urlparse(basic["url"]).hostname)
    try:
        if _is_ip_literal(host):
            ips = [host.strip("[]")]
        else:
            ips = resolve_host_ips(host)
    except Exception:  # noqa: BLE001
        return {"passed": False, "reason": "域名解析失败，无法确认访问地址", "detail": "dns_error", "checked_at": checked_at}
    if not ips:
        return {"passed": False, "reason": "域名解析失败，无法确认访问地址", "detail": "dns_error", "checked_at": checked_at}
    for ip in ips:
        if not is_public_ip(ip):
            return {
                "passed": False,
                "reason": "域名解析到私网或保留地址，已拒绝访问",
                "detail": "blocked_host",
                "checked_at": checked_at,
            }
    return {"passed": True, "reason": "URL 安全校验通过", "detail": "ok", "checked_at": checked_at, "url": basic["url"]}


def official_domain_check(
    url: str, source_type: str, settings: Settings | None = None, *, school: str | None = None, college: str | None = None
) -> dict[str, Any]:
    """官方域名核验：严格后缀白名单 + 来源类型一致性。"""

    checked_at = _now_iso()
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return {"passed": False, "reason": "链接无法解析", "detail": "invalid_url", "checked_at": checked_at}
    host = normalize_host(parsed.hostname)
    if not host or _is_ip_literal(host):
        return {"passed": False, "reason": "非官方白名单域名，不公开", "detail": "non_official_domain", "checked_at": checked_at}
    whitelist = build_whitelist(settings)
    allowed_domains: list[str]
    if source_type == "baoyanwang":
        allowed_domains = whitelist["by_type"]["baoyanwang"]
    elif source_type == "suda_college":
        allowed_domains = whitelist["by_type"]["suda"] + whitelist["by_type"]["suda_college"]
    else:
        allowed_domains = [item["host"] for item in whitelist["domains"]]
    if not any(host_matches_domain(host, domain) for domain in allowed_domains):
        return {
            "passed": False,
            "reason": "非官方白名单域名，不公开",
            "detail": "non_official_domain",
            "checked_at": checked_at,
        }
    return {
        "passed": True,
        "reason": "官方域名核验通过",
        "detail": "ok",
        "checked_at": checked_at,
        "host": host,
    }


class _TextExtractor(HTMLParser):
    """提取 HTML 标题与正文纯文本（跳过 script/style）。"""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript"}:
            self._skip_depth += 1
        elif tag_l == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag_l == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        text = re.sub(r"\s+", " ", data or "").strip()
        if not text:
            return
        if self._in_title:
            self.title_parts.append(text)
        else:
            self.text_parts.append(text)


def extract_text_from_body(body: bytes, content_type: str) -> tuple[str, str]:
    """从 HTML/纯文本/PDF 响应中提取标题与截取正文（≤8000 字符，不落库全文）。"""

    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype == "application/pdf" or body[:4] == b"%PDF":
        chunks = re.findall(rb"[ -~]{4,}", body[:200000])
        text = " ".join(chunk.decode("latin-1", errors="ignore") for chunk in chunks[:400])
        return "", text[:_MAX_EXCERPT]
    decoded = body.decode("utf-8", errors="replace")
    if "html" in ctype or "<html" in decoded.lower() or "<body" in decoded.lower():
        parser = _TextExtractor()
        try:
            parser.feed(decoded)
        except Exception:  # noqa: BLE001
            pass
        title = re.sub(r"\s+", " ", " ".join(parser.title_parts)).strip()[:300]
        text = re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()
        return title, text[:_MAX_EXCERPT]
    text = re.sub(r"\s+", " ", decoded).strip()
    return "", text[:_MAX_EXCERPT]


def _get_http_client(settings: Settings, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """构造核验用 HTTP 客户端（测试可 monkeypatch 注入 MockTransport）。"""

    timeout = float(getattr(settings, "crawl_timeout_seconds", 10.0) or 10.0)
    return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)


def _fail(code: str, reason: str, checked_at: str | None = None, **extra: Any) -> dict[str, Any]:
    result = {"passed": False, "reason": reason, "detail": code, "checked_at": checked_at or _now_iso()}
    result.update(extra)
    return result


def accessibility_check(
    url: str,
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """可访问性核验：只读 GET、同主机最多 3 次重定向、内容类型与登录/验证码检查。"""

    settings = settings or get_effective_settings()
    checked_at = _now_iso()
    safety = url_safety_check(url)
    if not safety["passed"]:
        return _fail(safety.get("detail", "unsafe_url"), safety["reason"], checked_at)
    current_url = safety["url"]
    origin_host = normalize_host(urlparse(current_url).hostname)
    headers = {"User-Agent": "YanTuAI-Crawl/1.0"}
    try:
        client = _get_http_client(settings, transport)
        with client:
            for _ in range(_MAX_REDIRECTS + 1):
                parsed = urlparse(current_url)
                if normalize_host(parsed.hostname) != origin_host:
                    return _fail("cross_host_redirect", "目标链接发生跨主机重定向，已拒绝访问", checked_at)
                with client.stream("GET", current_url, headers=headers) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            return _fail("redirect_error", "目标链接重定向缺少位置信息", checked_at)
                        target = urljoin(current_url, location)
                        target_parsed = urlparse(target)
                        if normalize_host(target_parsed.hostname) != origin_host:
                            return _fail("cross_host_redirect", "目标链接发生跨主机重定向，已拒绝访问", checked_at)
                        current_url = target
                        continue
                    status = response.status_code
                    if status in (401, 403):
                        return _fail("login_required", "页面需要登录或无权访问，无法确认公开内容", checked_at, status_code=status)
                    if status in (404, 410):
                        return _fail("not_found", "页面不存在或已失效", checked_at, status_code=status)
                    if status == 429:
                        return _fail("rate_limited", "目标站点访问受限频或请求过多", checked_at, status_code=status)
                    if status >= 500:
                        return _fail("upstream_error", "目标站点服务器错误，暂时无法核验", checked_at, status_code=status)
                    if not 200 <= status < 300:
                        return _fail("http_error", f"目标站点返回状态码 {status}", checked_at, status_code=status)
                    content_type = (response.headers.get("content-type") or "").strip()
                    ctype_base = content_type.split(";", 1)[0].strip().lower()
                    length_header = response.headers.get("content-length")
                    if length_header:
                        try:
                            if int(length_header) > _MAX_BODY_BYTES:
                                return _fail("response_too_large", "目标页面内容过大，已拒绝核验", checked_at)
                        except ValueError:
                            pass
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > _MAX_BODY_BYTES:
                            return _fail("response_too_large", "目标页面内容过大，已拒绝核验", checked_at)
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    if not ctype_base:
                        head = body[:1024].decode("utf-8", errors="ignore").lower()
                        if body[:4] == b"%PDF":
                            ctype_base = "application/pdf"
                        elif "<html" in head or "<!doctype html" in head or "<body" in head:
                            ctype_base = "text/html"
                        else:
                            ctype_base = "text/plain"
                    if ctype_base not in _ALLOWED_CONTENT_TYPES:
                        return _fail(
                            "unsupported_content_type",
                            "目标页面内容类型不在允许范围（仅支持 HTML/纯文本/PDF）",
                            checked_at,
                        )
                    title, text = extract_text_from_body(body, ctype_base)
                    haystack = f"{title} {text}".lower()
                    if any(marker.lower() in haystack for marker in _CAPTCHA_MARKERS):
                        return _fail("captcha_required", "页面要求验证码或人机验证，无法确认公开内容", checked_at)
                    if any(marker.lower() in haystack for marker in _LOGIN_MARKERS) and not any(
                        kw in haystack for kw in ("推免", "保研")
                    ):
                        return _fail("login_required", "页面需要登录，无法确认公开内容", checked_at)
                    return {
                        "passed": True,
                        "reason": "页面可公开访问",
                        "detail": "ok",
                        "checked_at": checked_at,
                        "status_code": status,
                        "final_url": current_url,
                        "content_type": ctype_base,
                        "title": title,
                        "text": text,
                        "excerpt": (title + "\n" + text).strip()[:4000],
                    }
            return _fail("too_many_redirects", "目标链接重定向次数过多", checked_at)
    except httpx.TimeoutException:
        return _fail("timeout", "目标页面访问超时", checked_at)
    except httpx.HTTPError:
        return _fail("network_error", "无法连接目标页面", checked_at)
    except Exception:  # noqa: BLE001
        return _fail("fetch_failed", "目标页面访问失败", checked_at)


def normalize_url_key(url: str) -> str:
    """链接比较键：归一 scheme/host、去默认端口与片段，忽略尾斜杠差异。"""

    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return str(url or "").strip().lower()
    host = normalize_host(parsed.hostname)
    port = parsed.port
    netloc = host
    if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = (parsed.path or "/").rstrip("/") or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme.lower()}://{netloc}{path}{query}"


def _contains_policy_keyword(text: str) -> bool:
    lowered = (text or "").lower()
    return any(kw.lower() in lowered for kw in POLICY_KEYWORDS)


def _parse_llm_json(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _call_llm_json(prompt: str, settings: Settings) -> tuple[dict[str, Any] | None, str | None]:
    """调用已接入模型并要求返回严格 JSON；未配置/降级/非法 JSON 返回 (None, None)。"""

    if not getattr(settings, "llm_configured", False):
        return None, None
    try:
        from app.llm.base import LLMMessage, LLMRequest
        from app.llm.factory import complete_with_fallback

        request = LLMRequest(
            messages=[
                LLMMessage(role="system", content="你是保研政策信息核验助手，只输出严格 JSON，不得编造链接。"),
                LLMMessage(role="user", content=prompt),
            ],
            metadata={"feature": "crawl_extract"},
        )
        result = asyncio.run(complete_with_fallback(request, settings=settings))
        if getattr(result, "degraded", False) or getattr(result, "provider", "") != "openai_compatible":
            return None, None
        parsed = _parse_llm_json(result.content)
        if parsed is None:
            return None, getattr(result, "model", None)
        return parsed, getattr(result, "model", None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("抓取内容识别模型调用失败（%s），使用规则降级", type(exc).__name__)
        return None, None


def _rule_extract(candidate: dict[str, Any], page: dict[str, Any]) -> dict[str, Any]:
    """规则抽取：从页面标题/正文与候选字段归纳基本信息。"""

    title = str(page.get("title") or candidate.get("title") or "").strip()[:256]
    text = str(page.get("text") or "")
    year: int | None = candidate.get("applicable_year")
    if year is None:
        match = re.search(r"(20\d{2})", f"{title} {text[:1000]}")
        if match:
            value = int(match.group(1))
            if 2000 <= value <= 2250:
                year = value
    date_match = re.search(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})", f"{title} {text[:1000]}")
    published_date = None
    if date_match:
        published_date = f"{date_match.group(1)}-{int(date_match.group(2)):02d}-{int(date_match.group(3)):02d}"
    base_summary = str(candidate.get("summary") or "").strip()
    if not base_summary:
        snippet = re.sub(r"\s+", " ", text[:260]).strip()
        base_summary = snippet or title
    policy_type = candidate.get("policy_type") or (
        "college_policy" if candidate.get("source_type") == "suda_college" else "transfer_policy"
    )
    return {
        "title": title or candidate.get("title") or "",
        "school": candidate.get("school"),
        "college": candidate.get("college"),
        "applicable_year": year,
        "published_date": published_date or candidate.get("published_date"),
        "policy_type": policy_type,
        "summary": base_summary[:2000],
        "key_points": [],
        "confidence": 0.6,
    }


def extract_candidate(candidate: dict[str, Any], settings: Settings | None = None) -> dict[str, Any]:
    """抓取阶段候选识别归纳（不发起 HTTP）：优先大模型严格 JSON，失败降级规则抽取。"""

    settings = settings or get_effective_settings()
    source_name = str(candidate.get("source_name") or "")
    excerpt = str(candidate.get("content_excerpt") or candidate.get("summary") or "")
    prompt = (
        "请根据下列来源页面摘要识别该候选链接是否为推免/保研政策相关内容，并输出严格 JSON 对象，"
        "字段：is_relevant(bool), policy_type('transfer_policy'|'college_policy'|'other'), school, college, "
        "applicable_year(int|null), published_date('YYYY-MM-DD'|null), title, summary, key_points(string[]), confidence(0-1)。"
        "不得生成或改写任何 URL。\n"
        f"标题：{candidate.get('title')}\n来源：{source_name}\n院校：{candidate.get('school') or ''}\n"
        f"学院：{candidate.get('college') or ''}\n摘要：{excerpt[:1500]}"
    )
    parsed, model = _call_llm_json(prompt, settings)
    if parsed is not None:
        result = _rule_extract(candidate, {"title": candidate.get("title"), "text": excerpt})
        if isinstance(parsed.get("title"), str) and parsed["title"].strip():
            result["title"] = parsed["title"].strip()[:256]
        for key in ("school", "college"):
            if isinstance(parsed.get(key), str) and parsed[key].strip():
                result[key] = parsed[key].strip()[:128]
        try:
            year_val = parsed.get("applicable_year")
            if year_val is not None:
                year_int = int(year_val)
                if 2000 <= year_int <= 2250:
                    result["applicable_year"] = year_int
        except (TypeError, ValueError):
            pass
        if isinstance(parsed.get("published_date"), str) and parsed["published_date"].strip():
            result["published_date"] = parsed["published_date"].strip()[:32]
        if parsed.get("policy_type") in {"transfer_policy", "college_policy", "other"}:
            result["policy_type"] = parsed["policy_type"]
        if isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
            result["summary"] = parsed["summary"].strip()[:2000]
        if isinstance(parsed.get("key_points"), list):
            result["key_points"] = [str(x).strip()[:300] for x in parsed["key_points"][:10] if str(x).strip()]
        try:
            result["confidence"] = float(parsed.get("confidence", 0.7))
        except (TypeError, ValueError):
            result["confidence"] = 0.7
        result["extracted_by"] = "llm"
        result["llm_model"] = model
        result["is_relevant"] = bool(parsed.get("is_relevant", True))
        return result
    rule = _rule_extract(candidate, {"title": candidate.get("title"), "text": excerpt})
    rule["key_points"] = []
    rule["extracted_by"] = "rule"
    rule["llm_model"] = None
    rule["is_relevant"] = _contains_policy_keyword(f"{rule['title']} {excerpt}")
    return rule


def content_match_check(
    candidate: dict[str, Any],
    page: dict[str, Any],
    settings: Settings | None = None,
    *,
    source_page_links: list[str] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """内容匹配核验：政策关键词 + 院校/学院 + 来源包含/主题相关；模型仅辅助判定，不生成 URL。"""

    settings = settings or get_effective_settings()
    checked_at = _now_iso()
    title = str(page.get("title") or "")
    text = str(page.get("text") or "")
    haystack = f"{title} {text}".lower()
    source_type = str(candidate.get("source_type") or "manual")
    if source_type != "manual":
        links = [normalize_url_key(u) for u in (source_page_links or []) if str(u).strip()]
        if links and normalize_url_key(str(candidate.get("candidate_url") or "")) not in links:
            return _fail("url_not_in_source", "来源页面中未发现该候选链接，无法确认来源", checked_at)

    has_keyword = _contains_policy_keyword(haystack)
    school = str(candidate.get("school") or "").strip()
    college = str(candidate.get("college") or "").strip()
    names = [name for name in (school, college) if name]
    name_matched = any(name.lower() in haystack for name in names)
    if not names:
        name_matched = "苏州大学" in haystack or "suda" in haystack.lower() or "推免" in haystack or "保研" in haystack

    rule_passed = has_keyword and name_matched
    if source_type == "manual":
        manual_title = str(candidate.get("title") or "").lower()
        topic_tokens = [tok for tok in re.split(r"[\s/·、,，:：\-]+", manual_title) if len(tok) >= 2]
        if topic_tokens and not any(tok in haystack for tok in topic_tokens) and not has_keyword:
            rule_passed = False

    parsed: dict[str, Any] | None = None
    model_used: str | None = None
    if use_llm:
        prompt = (
            "请判断以下页面内容是否与目标推免/保研政策相关，只输出严格 JSON："
            "{is_relevant: bool, policy_type: 'transfer_policy'|'college_policy'|'other', school, college, "
            "applicable_year: int|null, published_date: 'YYYY-MM-DD'|null, title, summary, key_points: string[], confidence: number}。"
            "不得生成任何新 URL。\n"
            f"候选标题：{candidate.get('title')}\n候选链接：{candidate.get('candidate_url')}\n"
            f"来源：{candidate.get('source_name')}\n目标院校：{school}\n目标学院：{college}\n"
            f"页面标题：{title[:300]}\n页面正文摘录：{text[:3000]}"
        )
        parsed, model_used = _call_llm_json(prompt, settings)

    if parsed is not None:
        is_relevant = parsed.get("is_relevant")
        if is_relevant is False:
            return _fail("content_mismatch", "模型判定页面内容与目标院校/推免政策不匹配", checked_at)
        if is_relevant is True and not has_keyword:
            # 模型判定相关但页面缺少关键词，保守要求规则同时命中关键词，避免误判
            return _fail("content_mismatch", "页面内容未包含推免/保研政策关键词", checked_at)
        if not rule_passed:
            return _fail("content_mismatch", "页面内容与目标院校/推免政策不匹配", checked_at)
        base = _rule_extract(candidate, page)
        for key in ("title", "school", "college", "summary", "published_date"):
            if isinstance(parsed.get(key), str) and parsed[key].strip():
                base[key] = parsed[key].strip()[: (256 if key == "title" else 2000)]
        try:
            year_val = parsed.get("applicable_year")
            if year_val is not None:
                year_int = int(year_val)
                if 2000 <= year_int <= 2250:
                    base["applicable_year"] = year_int
        except (TypeError, ValueError):
            pass
        if parsed.get("policy_type") in {"transfer_policy", "college_policy", "other"}:
            base["policy_type"] = parsed["policy_type"]
        if isinstance(parsed.get("key_points"), list):
            base["key_points"] = [str(x).strip()[:300] for x in parsed["key_points"][:10] if str(x).strip()]
        base["extracted_by"] = "llm"
        base["llm_model"] = model_used
        base["confidence"] = float(parsed.get("confidence", 0.75)) if isinstance(parsed.get("confidence"), (int, float)) else 0.75
        return {
            "passed": True,
            "reason": "内容与目标院校/推免政策匹配",
            "detail": "ok",
            "checked_at": checked_at,
            "extracted": base,
        }

    if not rule_passed:
        if not has_keyword:
            return _fail("content_mismatch", "页面内容未包含推免/保研政策关键词", checked_at)
        return _fail("content_mismatch", "页面内容与目标院校/学院不匹配", checked_at)
    extracted = _rule_extract(candidate, page)
    extracted["extracted_by"] = "rule"
    extracted["llm_model"] = None
    extracted["key_points"] = []
    return {
        "passed": True,
        "reason": "内容与目标院校/推免政策匹配（规则核验）",
        "detail": "ok",
        "checked_at": checked_at,
        "extracted": extracted,
    }


def verify_candidate(
    candidate: dict[str, Any],
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    source_page_links: list[str] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """执行四类核验：url_safety → official_domain → accessibility → content_match。"""

    settings = settings or get_effective_settings()
    url = str(candidate.get("candidate_url") or "")
    source_type = str(candidate.get("source_type") or "manual")
    verification: dict[str, Any] = {}
    url_result = url_safety_check(url)
    verification["url_safety"] = url_result
    if not url_result["passed"]:
        remaining = _fail("skipped", "前置核验未通过")
        verification["official_domain"] = remaining
        verification["accessibility"] = remaining
        verification["content_match"] = remaining
        return {
            "passed": False,
            "failure_reason": url_result["reason"],
            "verification": verification,
            "extracted": None,
        }
    official_result = official_domain_check(
        url,
        source_type,
        settings,
        school=candidate.get("school"),
        college=candidate.get("college"),
    )
    verification["official_domain"] = official_result
    if not official_result["passed"]:
        remaining = _fail("skipped", "前置核验未通过")
        verification["accessibility"] = remaining
        verification["content_match"] = remaining
        return {
            "passed": False,
            "failure_reason": official_result["reason"],
            "verification": verification,
            "extracted": None,
        }
    access_result = accessibility_check(url, settings, transport=transport)
    # 去掉可能较大的正文，仅保留摘要与匹配所需文本放在内存中，不落库全文
    page_text = access_result.get("text", "")
    page_title = access_result.get("title", "")
    access_stored = {
        key: value
        for key, value in access_result.items()
        if key not in {"text"}
    }
    if "excerpt" in access_stored:
        access_stored["excerpt"] = str(access_stored["excerpt"])[:2000]
    verification["accessibility"] = access_stored
    if not access_result["passed"]:
        verification["content_match"] = _fail("skipped", "前置核验未通过")
        return {
            "passed": False,
            "failure_reason": access_result["reason"],
            "verification": verification,
            "extracted": None,
        }
    content_result = content_match_check(
        candidate,
        {"title": page_title, "text": page_text},
        settings,
        source_page_links=source_page_links,
        use_llm=use_llm,
    )
    verification["content_match"] = {
        key: value for key, value in content_result.items() if key != "extracted"
    }
    if not content_result["passed"]:
        return {
            "passed": False,
            "failure_reason": content_result["reason"],
            "verification": verification,
            "extracted": None,
        }
    extracted = content_result.get("extracted") or {}
    extracted["content_excerpt"] = (page_title + "\n" + page_text).strip()[:4000]
    return {
        "passed": True,
        "failure_reason": None,
        "verification": verification,
        "extracted": extracted,
    }
