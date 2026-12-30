"""保研信息网经验分享外链同步服务（规则模式，不使用大模型）。

流程：读取保研信息网 PC 端公开“经验分享”文章列表 → 调用公开文章详情接口 →
解密站点前端返回的详情数据 → 提取正文中真实出现的外部链接（office_url、
sign_up_url、Quill 正文链接与纯文本 URL）→ 过滤站内导航、图片资源和推广链接 →
按规范化 URL 去重 → 生成知识库中心可展示的 experience_links.json。

边界与原则：
- 只访问保研信息网公开接口，不提交账号密码、Cookie 或登录操作；遇到 401/403/429 立即失败并保留旧数据；
- 不编造原文链接：没有外链的经验分享文章只记入缺口清单；
- 每条数据保留 source_url（保研信息网详情页）作为发现来源，但公开卡片跳转字段 url 一定是非保研信息网链接；
- 详情解密使用站点 PC 前端公开使用的 AES-GCM 参数（不是用户凭证），并复用 baoyanwang_service 的公开请求签名；
- 同步仅在全部文章处理完成后原子替换 JSON 文件，失败不覆盖既有数据。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import ExperienceSyncRun, new_id, utcnow
from app.db.session import get_session_factory
from app.services import audit_service, credential_service
from app.services.baoyanwang_service import BaoyanwangError, _api_auth_headers
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.experience_sync")

EXPERIENCE_CATEGORY = "经验分享"
EXPERIENCE_LIST_URL = "http://pc.baoyanwang.com.cn/articles?category=%E7%BB%8F%E9%AA%8C%E5%88%86%E4%BA%AB"
EXPERIENCE_DETAIL_URL_TEMPLATE = "http://pc.baoyanwang.com.cn/articles/{article_id}"
_API_PAGE_SIZE = 100
_DETAIL_WORKERS = 3
_RETRY_ATTEMPTS = 3
_MIN_REQUEST_INTERVAL_SECONDS = 1.0
_BAOYANWANG_DETAIL_KEY = b"12345678901234567890123456789012"
_MAX_URL_LENGTH = 500
_URL_TEXT_RE = re.compile(r"https?://[^\s<>\"'，。；、）】]+", re.IGNORECASE)
_DATE_RE = re.compile(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})")
_PROMO_RE = re.compile(
    r"训练营|保研岛|保研资料|资料\s*[|｜]|领取|加群|进群|扫码|课程|咨询|会员|购买|"
    r"优惠|公益|免费领|直播|公众号|二维码|关注|福利|抽奖|拼团|限时|折扣|报名即|名额有限|"
    r"保研面试|面试训练"
)
_GENERIC_LABELS = {"点击查看", "点击跳转", "点击报名", "查看原文", "原文", "详情", "链接", "网址", "官网", "这里", "点击"}
_BLOCKED_HOST_SUFFIXES = ("baoyanwang.com.cn",)
_KNOWN_SOURCE_NAMES = {
    "mp.weixin.qq.com": "微信公众平台",
    "yz.chsi.com.cn": "中国研究生招生信息网",
    "www.jwc.shu.edu.cn": "上海大学教务处",
    "gjcxcy.bjtu.edu.cn": "国家级大学生创新创业训练计划",
    "www.ia.cas.cn": "中国科学院自动化研究所",
    "law.sysu.edu.cn": "中山大学法学院",
    "jwxt.scau.edu.cn": "华南农业大学教务系统",
    "jwc.bit.edu.cn": "北京理工大学教务部",
    "cy.ncss.org.cn": "全国大学生创业服务网",
    "www.tiaozhanbei.net": "挑战杯官网",
    "www.chuangqingchun.net": "创青春官网",
    "www.nuedc.com.cn": "全国大学生电子设计竞赛",
    "www.nuedcchina.com": "全国大学生电子设计竞赛",
    "www.gcxl.edu.cn": "全国大学生工程训练综合能力竞赛",
    "umic.ckcest.cn": "全国大学生机械创新设计大赛",
    "www.mcm.edu.cn": "全国大学生数学建模竞赛",
    "www.jienengjianpai.org": "全国大学生节能减排社会实践与科技竞赛",
    "crc.drct-caa.org.cn": "中国机器人大赛",
    "www.robomaster.com": "RoboMaster 机甲大师赛",
    "www.cnrobocon.net": "RoboCon 机器人大赛",
    "www.siemenscup-cimc.org.cn": "西门子杯中国智能制造挑战赛",
    "iche.zju.edu.cn": "浙江大学工程创新与竞赛",
    "jsjds.ruc.edu.cn": "中国人民大学计算机设计大赛",
    "www.china-cssc.org": "中国大学生服务外包创新创业大赛",
    "www.c4best.cn": "中国大学生计算机设计大赛",
    "cmes-imic.org.cn": "中国大学生机械工程创新创意大赛",
    "dasai.lanqiao.cn": "蓝桥杯大赛",
    "www.cnsoftbei.com": "中国软件杯大学生软件设计大赛",
    "www.ncda.org.cn": "全国高校数字艺术设计大赛",
    "www.chinaus-maker.org": "中国大学生工程实践与创新能力大赛",
    "www.saikr.com": "赛氪竞赛平台",
    "www.hie.edu.cn": "中国国际大学生创新大赛",
}

_sleep = time.sleep
_slot_lock = threading.Lock()
_active_run_id: str | None = None
# 经验链接文件共享写锁：同步任务与运营 CRUD 共用，避免并发读改写互相覆盖
EXPERIENCE_LOCK = threading.RLock()
_ADMIN_ONLY_ITEM_FIELDS = frozenset(
    {"display_status", "manual_override", "created_by", "updated_by", "created_at", "updated_at", "deleted_at"}
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _redact(text: str | None) -> str | None:
    if not text:
        return text
    try:
        return credential_service.redact_sensitive(text)
    except Exception:  # noqa: BLE001
        return text


def _clean_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _clean_inline(value: Any) -> str:
    return re.sub(r"\s+", " ", _clean_text(value)).strip()


def _try_acquire_slot(run_id: str) -> bool:
    global _active_run_id
    with _slot_lock:
        if _active_run_id is not None and _active_run_id != run_id:
            return False
        _active_run_id = run_id
        return True


def _release_slot(run_id: str | None = None) -> None:
    global _active_run_id
    with _slot_lock:
        if run_id is None or _active_run_id == run_id:
            _active_run_id = None


def knowledge_dir(settings: Any | None = None) -> Path:
    """解析知识库数据目录（测试可 monkeypatch 本函数指向临时目录）。"""

    settings = settings or get_effective_settings()
    raw = Path(str(getattr(settings, "knowledge_dir", "./data/knowledge") or "./data/knowledge")).expanduser()
    if not raw.is_absolute():
        cwd_candidate = Path.cwd() / raw
        if cwd_candidate.exists():
            return cwd_candidate.resolve()
        raw = Path(__file__).resolve().parents[4] / raw
    return raw.resolve()


def experience_links_path(settings: Any | None = None) -> Path:
    return knowledge_dir(settings) / "experience_links.json"


def _is_baoyanwang_host(host: str) -> bool:
    normalized = (host or "").strip().lower().rstrip(".")
    return any(normalized == base or normalized.endswith("." + base) for base in _BLOCKED_HOST_SUFFIXES)


def _host_is_public(host: str) -> bool:
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized or normalized in {"localhost", "localhost.localdomain"} or normalized.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(normalized.strip("[]"))
    except ValueError:
        return "." in normalized
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast)


def canonicalize_external_url(value: Any) -> str | None:
    """把正文中的 URL 规范化为可展示、可去重的外部链接；非法/站内链接返回 None。"""

    text = _clean_text(value)
    if not text or len(text) > _MAX_URL_LENGTH:
        return None
    text = text.strip("<>\"'()[]{}，。；：！？、）】")
    text = text.rstrip(".,;:!?)]}，。；：！？）】")
    if not text.lower().startswith(("http://", "https://")):
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if scheme not in {"http", "https"} or not host or not _host_is_public(host):
        return None
    if parsed.username or parsed.password:
        return None
    if _is_baoyanwang_host(host):
        return None
    if host == "mp.weixin.qq.com":
        query = parse_qs(parsed.query)
        required = ("__biz", "mid", "idx", "sn")
        if all(query.get(key) for key in required):
            clean_query = urlencode([(key, query[key][0]) for key in required], safe="=+/")
            return f"https://mp.weixin.qq.com/s?{clean_query}"
        if parsed.path.startswith("/s/"):
            return urlunparse(("https", "mp.weixin.qq.com", parsed.path.rstrip("/"), "", "", ""))
    netloc = parsed.netloc.lower()
    return urlunparse((scheme, netloc, parsed.path or "/", parsed.params, parsed.query, ""))

class _HtmlContentParser(HTMLParser):
    """把 HTML 正文中的链接与文本转换为类 Quill ops，便于复用统一提取逻辑。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ops: list[dict[str, Any]] = []
        self._href: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key.lower(): value or "" for key, value in attrs}
        if tag.lower() == "a":
            self._href = attr_map.get("href") or None
            self._anchor_text = []
        elif tag.lower() == "img" and attr_map.get("src"):
            self.ops.append({"insert": {"image": attr_map["src"]}})
        elif tag.lower() in {"br", "p", "div", "li", "tr"} and self._href is None:
            self.ops.append({"insert": "\n"})

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._anchor_text.append(data)
        elif data:
            self.ops.append({"insert": data})

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.ops.append({"insert": "".join(self._anchor_text), "attributes": {"link": self._href}})
            self._href = None
            self._anchor_text = []


def _content_ops(article: dict[str, Any]) -> list[dict[str, Any]]:
    raw = article.get("content")
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        if isinstance(raw.get("ops"), list):
            return [item for item in raw["ops"] if isinstance(item, dict)]
        for key in ("p", "content", "text", "description"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return [{"insert": value}]
        return []
    if not isinstance(raw, str) or not raw.strip():
        return []
    candidate = raw.strip()
    if candidate.startswith(("[", "{")):
        try:
            parsed = json.loads(candidate)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("ops"), list):
                return [item for item in parsed["ops"] if isinstance(item, dict)]
            for key in ("p", "content", "text", "description"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    return [{"insert": value}]
            return []
    if "<" in candidate and ">" in candidate:
        parser = _HtmlContentParser()
        try:
            parser.feed(candidate)
            parser.close()
        except Exception:  # noqa: BLE001
            return [{"insert": candidate}]
        return parser.ops
    return [{"insert": candidate}]


def _plain_text_from_ops(ops: list[dict[str, Any]]) -> str:
    return "".join(op.get("insert") for op in ops if isinstance(op.get("insert"), str))


def _near_text(ops: list[dict[str, Any]], index: int, direction: int, limit: int = 260) -> str:
    parts: list[str] = []
    total = 0
    cursor = index + direction
    while 0 <= cursor < len(ops) and total < limit:
        insert = ops[cursor].get("insert")
        if isinstance(insert, str) and insert:
            parts.append(insert)
            total += len(insert)
        cursor += direction
    if direction < 0:
        return "".join(reversed(parts))[-limit:]
    return "".join(parts)[:limit]


def _iter_link_occurrences(article: dict[str, Any]) -> list[dict[str, Any]]:
    occurrences: list[dict[str, Any]] = []
    for field_name in ("office_url", "sign_up_url"):
        value = article.get(field_name)
        if isinstance(value, str) and value.strip().lower().startswith(("http://", "https://")):
            occurrences.append({"url": value.strip(), "link_kind": field_name, "label": "", "context_before": "", "context_after": ""})
    ops = _content_ops(article)
    for index, op in enumerate(ops):
        attrs = op.get("attributes") if isinstance(op.get("attributes"), dict) else {}
        link = attrs.get("link")
        insert = op.get("insert")
        label = insert if isinstance(insert, str) else ""
        before = _near_text(ops, index, -1)
        after = _near_text(ops, index, 1)
        if isinstance(link, str) and link.strip().lower().startswith(("http://", "https://")):
            occurrences.append({"url": link.strip(), "link_kind": "content_link", "label": label, "context_before": before, "context_after": after})
        if isinstance(insert, str):
            for match in _URL_TEXT_RE.finditer(insert):
                occurrences.append({
                    "url": match.group(0),
                    "link_kind": "content_text",
                    "label": "",
                    "context_before": (before + " " + insert[: match.start()])[-300:],
                    "context_after": (insert[match.end() :] + " " + after)[:220],
                })
    return occurrences


def _is_promotional(label: str, before: str, after: str) -> bool:
    """只过滤链接文字本身或紧邻无文字链接的推广内容，避免误伤相邻的正常外链。"""

    if label and _PROMO_RE.search(label):
        return True
    if not label and _PROMO_RE.search(f"{before[-60:]} {after[:60]}"):
        return True
    return False


def _clean_link_label(label: Any) -> str:
    text = re.sub(r"[👉➤➡→]", "", _URL_TEXT_RE.sub("", _clean_inline(label)))
    text = re.sub(r"^[\s•·\-–—>]+|[\s•·\-–—>]+$", "", text)
    text = text.strip(" \t\r\n.。…")
    if not text or len(text) < 2 or text.lower().startswith("http") or text in _GENERIC_LABELS:
        return ""
    return text[:98].rstrip() + "…" if len(text) > 100 else text


def _derive_title_from_context(before: str) -> str:
    raw_lines = [line.strip() for line in _clean_text(before).split("\n") if line.strip()]
    for line in reversed(raw_lines):
        candidate = re.sub(r"[👉➤➡→]", "", line)
        candidate = re.sub(r"^(?:\d+[\s、.．)）]+|[-*•]\s*)", "", candidate).strip()
        candidate = re.sub(r"^[\s•·\-–—>]+", "", candidate).strip()
        candidate = re.sub(r"^(?:官网|网址|链接|网站|原文|来源|详情)\s*[：:]\s*", "", candidate).strip()
        candidate = candidate.rstrip("（(：:，,。；;—- ").strip()
        if not candidate or len(candidate) < 2 or len(candidate) > 70 or _URL_TEXT_RE.search(candidate) or candidate in _GENERIC_LABELS:
            continue
        if candidate.endswith(("的", "在", "到", "为", "是", "和", "与", "或", "及")):
            continue
        if re.search(r"[\u4e00-\u9fffA-Za-z]", candidate):
            return candidate[:100]
    return ""


def _article_title(article: dict[str, Any]) -> str:
    return _clean_inline(article.get("title") or article.get("sub_title") or "保研信息网经验分享文章")


def _article_date(article: dict[str, Any], fallback: str) -> str:
    for key in ("updated_time", "created_at", "updated_at"):
        match = _DATE_RE.search(str(article.get(key) or ""))
        if match:
            year, month, day = (int(match.group(i)) for i in (1, 2, 3))
            if 2000 <= year <= 2100:
                return f"{year:04d}-{month:02d}-{day:02d}"
    return fallback


def _article_excerpt(article: dict[str, Any], limit: int = 120) -> str:
    text = _URL_TEXT_RE.sub(" ", _plain_text_from_ops(_content_ops(article)))
    text = _clean_inline(re.sub(r"[\ue000-\uf8ff]", "", text))
    return text[:limit].rstrip("，。；…") if text else ""


def _source_name_for_host(host: str) -> str:
    normalized = (host or "").lower().rstrip(".")
    return _KNOWN_SOURCE_NAMES.get(normalized) or normalized.removeprefix("www.") or "外部来源"


def _tags_from_article(article: dict[str, Any]) -> list[str]:
    raw = article.get("tags")
    values: list[str] = []
    if isinstance(raw, list):
        values = [str(item).strip() for item in raw]
    elif isinstance(raw, str):
        values = [item.strip() for item in re.split(r"[,，、;；]", raw)]
    values = [item for item in values if item and len(item) <= 40]
    return list(dict.fromkeys(["经验分享", *values]))[:8]


def _detail_url(article_id: Any) -> str:
    return EXPERIENCE_DETAIL_URL_TEMPLATE.format(article_id=article_id)


def build_experience_dataset(
    fetch_payload: dict[str, Any],
    *,
    collected_at: datetime | None = None,
    list_url: str = EXPERIENCE_LIST_URL,
) -> dict[str, Any]:
    """把拉取结果构建为可发布的经验分享外链数据集（纯函数，便于测试）。"""

    now = collected_at or _now()
    fallback_date = now.date().isoformat()
    articles = [
        item for item in (fetch_payload.get("articles") or [])
        if isinstance(item, dict) and (not item.get("category") or str(item.get("category")) == EXPERIENCE_CATEGORY)
    ]
    details = fetch_payload.get("details") if isinstance(fetch_payload.get("details"), dict) else {}
    failed_by_id = {
        str(item.get("article_id")): item
        for item in (fetch_payload.get("failed_details") or [])
        if isinstance(item, dict)
    }
    entries: dict[str, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    articles_scanned = articles_with_links = detail_failed = links_seen = 0
    skipped_promotional = skipped_internal = skipped_invalid = 0

    for listing_row in articles:
        article_id = str(listing_row.get("id") or listing_row.get("article_id") or "").strip()
        title = _article_title(listing_row)
        detail = details.get(article_id)
        if detail is None and article_id.isdigit():
            detail = details.get(int(article_id))
        if not article_id:
            gaps.append({"article_id": "", "title": title, "reason": "article_id_missing"})
            continue
        if not isinstance(detail, dict):
            detail_failed += 1
            failure = failed_by_id.get(article_id) or {}
            gaps.append({
                "article_id": article_id,
                "title": title,
                "reason": "detail_fetch_failed",
                "error_code": failure.get("error_code") or "detail_unavailable",
                "error_message": _redact(failure.get("error_message")) or "文章详情未返回",
            })
            continue
        articles_scanned += 1
        article = {**listing_row, **detail, "id": article_id}
        article_title = _article_title(article)
        date_text = _article_date(article, fallback_date)
        excerpt = _article_excerpt(article)
        seen_in_article: set[str] = set()
        kept_in_article = 0
        article_had_promotional = False
        for occurrence in _iter_link_occurrences(article):
            links_seen += 1
            raw_url = str(occurrence.get("url") or "")
            canonical = canonicalize_external_url(raw_url)
            if not canonical:
                parsed = urlparse(raw_url) if "://" in raw_url else None
                if parsed is not None and _is_baoyanwang_host(parsed.hostname or ""):
                    skipped_internal += 1
                elif parsed is not None:
                    skipped_invalid += 1
                continue
            if canonical in seen_in_article:
                continue
            seen_in_article.add(canonical)
            label = _clean_link_label(occurrence.get("label"))
            before = str(occurrence.get("context_before") or "")
            after = str(occurrence.get("context_after") or "")
            if _is_promotional(label, before, after):
                skipped_promotional += 1
                article_had_promotional = True
                continue
            kept_in_article += 1
            host = (urlparse(canonical).hostname or "").lower()
            source_name = _source_name_for_host(host)
            derived_title = _derive_title_from_context(before)
            if label:
                # 短链接文字（如“北京大学”“法学院”）容易脱离上下文，保留所属文章标题作为前缀
                display_title = label if len(label) > 12 or article_title in label else f"{article_title}｜{label}"
            elif occurrence.get("link_kind") == "content_text":
                # 纯文本 URL 多出现在句子中，上下文不是标题，使用所属经验分享文章标题
                display_title = article_title
            elif derived_title:
                display_title = derived_title
            else:
                display_title = article_title
            summary = (
                f"保研信息网《{article_title}》正文外部链接，来源为{source_name}"
                + (f"：{label}" if label else "")
                + "。"
                + (f"文章摘录：{excerpt}" if excerpt else "")
            )[:260]
            if canonical not in entries:
                entries[canonical] = {
                    "id": "exp_" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12],
                    "title": display_title,
                    "url": canonical,
                    "source_name": source_name,
                    "source_host": host,
                    "summary": summary,
                    "updated_date": date_text,
                    "tags": _tags_from_article(article),
                    "source_url": _detail_url(article_id),
                    "baoyanwang_url": _detail_url(article_id),
                    "source_article_id": article_id,
                    "source_article_title": article_title,
                    "link_label": label,
                    "link_kind": occurrence.get("link_kind") or "content_link",
                    "discovered_via": "保研信息网",
                    "source_note": "保研信息网公开经验分享文章正文中的外部链接；公开卡片跳转外部来源，不跳转保研信息网站内页。",
                    "confidence_note": "链接来自保研信息网公开文章正文，已做协议、域名与推广词规则过滤；未对目标站点内容作二次人工复核。",
                    "related_articles": [{"article_id": article_id, "title": article_title, "source_url": _detail_url(article_id)}],
                    "related_article_count": 1,
                }
            else:
                entry = entries[canonical]
                related = entry.setdefault("related_articles", [])
                if not any(str(item.get("article_id")) == article_id for item in related if isinstance(item, dict)):
                    related.append({"article_id": article_id, "title": article_title, "source_url": _detail_url(article_id)})
                    entry["related_article_count"] = len(related)
                if entry.get("title") == entry.get("source_article_title") and display_title != article_title:
                    entry["title"] = display_title
                if not entry.get("link_label") and label:
                    entry["link_label"] = label
        if kept_in_article:
            articles_with_links += 1
        else:
            gaps.append({
                "article_id": article_id,
                "title": article_title,
                "reason": "only_promotional_links" if article_had_promotional else "no_external_link",
            })

    items = list(entries.values())
    title_counts: dict[str, int] = {}
    for item in items:
        title_counts[item["title"]] = title_counts.get(item["title"], 0) + 1
    used_titles: set[str] = set()
    for item in items:
        if title_counts.get(item["title"], 0) > 1:
            candidate = f"{item['title']}（{item.get('source_name') or item.get('source_host')}）"
            if candidate in used_titles:
                candidate = f"{candidate}·{item['id'][-4:]}"
            item["title"] = candidate
        used_titles.add(item["title"])
        item["related_article_count"] = len(item.get("related_articles") or [])
        item["related_articles"] = (item.get("related_articles") or [])[:30]

    gaps_by_reason: dict[str, int] = {}
    for gap in gaps:
        reason = str(gap.get("reason") or "unknown")
        gaps_by_reason[reason] = gaps_by_reason.get(reason, 0) + 1
    stats = {
        "articles_total": len(articles),
        "articles_scanned": articles_scanned,
        "articles_with_external_links": articles_with_links,
        "articles_without_external_links": sum(1 for gap in gaps if gap.get("reason") in {"no_external_link", "only_promotional_links"}),
        "detail_failed": detail_failed,
        "links_seen": links_seen,
        "links_published": len(items),
        "links_skipped_promotional": skipped_promotional,
        "links_skipped_internal": skipped_internal,
        "links_skipped_invalid": skipped_invalid,
        "gaps_total": len(gaps),
        "gaps_by_reason": gaps_by_reason,
    }
    return {
        "schema_version": "1.0",
        "updated_at": fallback_date,
        "collected_at": _iso(now),
        "note": "知识库中心经验分享：由保研信息网公开经验分享文章正文指向的非保研信息网外部链接汇总；每条保留保研信息网详情页作为发现来源，公开卡片只跳转外部链接；无外链文章记录在 gaps 中，不编造原文。",
        "source": {
            "name": "保研信息网",
            "category": EXPERIENCE_CATEGORY,
            "list_url": list_url,
            "detail_url_template": EXPERIENCE_DETAIL_URL_TEMPLATE,
        },
        "stats": stats,
        "gaps": gaps,
        "items": items,
    }

class BaoyanwangExperienceClient:
    """保研信息网公开文章接口只读客户端（无需登录凭证；支持注入替换用于测试）。"""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        request_interval_seconds: float | None = None,
    ) -> None:
        self.settings = settings or get_effective_settings()
        self._own_client = client is None
        self.client = client or httpx.Client(
            timeout=float(getattr(self.settings, "baoyanwang_timeout_seconds", 20.0) or 20.0),
            follow_redirects=True,
            transport=transport,
        )
        # 同一站点全局限速：默认每两次公开请求至少间隔 1 秒，避免对目标站点造成压力
        interval = _MIN_REQUEST_INTERVAL_SECONDS if request_interval_seconds is None else float(request_interval_seconds)
        self._request_interval_seconds = max(0.0, interval)
        self._request_gate = threading.Lock()
        self._last_request_at = 0.0

    def close(self) -> None:
        if self._own_client:
            self.client.close()

    def _api_base_url(self) -> str:
        raw = str(getattr(self.settings, "baoyanwang_api_base_url", "") or "").strip() or "http://api.baoyanwang.com.cn/api/v1/"
        parsed = urlparse(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise BaoyanwangError("invalid_url", "保研网公开 API 地址配置无效")
        return raw.rstrip("/") + "/"

    def _wait_request_slot(self) -> None:
        """跨线程串行预约请求时隙，保证单站点请求间隔不小于配置值。"""

        if self._request_interval_seconds <= 0:
            return
        with self._request_gate:
            now = time.monotonic()
            wait = self._request_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                _sleep(wait)
            self._last_request_at = time.monotonic()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self._api_base_url()}{path.lstrip('/')}"
        last_error: BaoyanwangError | None = None
        for attempt in range(_RETRY_ATTEMPTS):
            self._wait_request_slot()
            try:
                response = self.client.get(url, params=params, headers=_api_auth_headers())
            except httpx.TimeoutException:
                last_error = BaoyanwangError("timeout", "保研网经验分享接口请求超时")
                if attempt + 1 < _RETRY_ATTEMPTS:
                    _sleep(0.5 * (attempt + 1))
                    continue
                raise last_error
            except httpx.RequestError:
                last_error = BaoyanwangError("network_error", "无法连接保研网经验分享接口")
                if attempt + 1 < _RETRY_ATTEMPTS:
                    _sleep(0.5 * (attempt + 1))
                    continue
                raise last_error
            if response.status_code == 429:
                raise BaoyanwangError("rate_limited", "保研网经验分享接口触发限频，请稍后重试")
            if response.status_code == 401:
                raise BaoyanwangError("login_expired", "保研网经验分享接口要求登录或拒绝访问，已停止")
            if response.status_code == 403:
                raise BaoyanwangError("page_structure_changed", "保研网经验分享接口拒绝访问，已停止且未绕过站点限制")
            if response.status_code >= 500:
                last_error = BaoyanwangError("network_error", f"保研网经验分享接口暂时不可用（HTTP {response.status_code}）")
                if attempt + 1 < _RETRY_ATTEMPTS:
                    _sleep(0.5 * (attempt + 1))
                    continue
                raise last_error
            if response.status_code != 200:
                raise BaoyanwangError("network_error", f"保研网经验分享接口返回 HTTP {response.status_code}")
            try:
                data = response.json()
            except Exception as exc:  # noqa: BLE001
                raise BaoyanwangError("parse_error", "保研网经验分享接口返回内容无法解析") from exc
            if not isinstance(data, dict) or not data.get("success"):
                raise BaoyanwangError("page_structure_changed", "保研网经验分享接口返回失败")
            return data
        raise last_error or BaoyanwangError("network_error", "保研网经验分享接口请求失败")

    def fetch_article_list(self, max_articles: int | None = None) -> dict[str, Any]:
        limit = int(max_articles) if max_articles is not None else None
        if limit is not None and limit < 1:
            raise BaoyanwangError("invalid_url", "max_articles 必须为正整数")
        articles: list[dict[str, Any]] = []
        page = 1
        total: int | None = None
        while page <= 100:
            data = self._get_json("articles", {"page": page, "size": _API_PAGE_SIZE, "all": 1, "category": EXPERIENCE_CATEGORY})
            result = data.get("result")
            if isinstance(result, dict) and isinstance(result.get("content"), list):
                rows = [item for item in result.get("content") or [] if isinstance(item, dict)]
                try:
                    if result.get("total_count") is not None:
                        total = int(result.get("total_count"))
                except (TypeError, ValueError):
                    total = total
            elif isinstance(result, list):
                rows = [item for item in result if isinstance(item, dict)]
                total = len(rows)
            else:
                raise BaoyanwangError("page_structure_changed", "保研网经验分享列表结构异常")
            for row in rows:
                if row.get("id") is None:
                    continue
                articles.append(row)
                if limit is not None and len(articles) >= limit:
                    return {"articles": articles, "total": max(limit, len(articles))}
            if not rows or len(rows) < _API_PAGE_SIZE:
                break
            if total is not None and len(articles) >= total:
                break
            page += 1
        if not articles:
            raise BaoyanwangError("page_structure_changed", "保研网经验分享列表为空")
        return {"articles": articles, "total": total if total is not None else len(articles)}

    def fetch_article_detail(self, article_id: Any) -> dict[str, Any]:
        data = self._get_json(f"articles/{article_id}")
        result = data.get("result")
        if isinstance(result, str):
            if data.get("encrypt"):
                try:
                    raw = base64.b64decode(result)
                    if len(raw) < 29:
                        raise ValueError("ciphertext too short")
                    plaintext = AESGCM(_BAOYANWANG_DETAIL_KEY).decrypt(raw[:12], raw[12:], None)
                    result = json.loads(plaintext.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    raise BaoyanwangError("parse_error", "保研网经验分享文章详情解密失败") from exc
            else:
                try:
                    result = json.loads(result)
                except (TypeError, ValueError) as exc:
                    raise BaoyanwangError("parse_error", "保研网经验分享文章详情不是有效 JSON") from exc
        if not isinstance(result, dict):
            raise BaoyanwangError("page_structure_changed", "保研网经验分享文章详情结构异常")
        return result


def fetch_experience_payload(
    settings: Settings | None = None,
    *,
    client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    max_articles: int | None = None,
    detail_workers: int = _DETAIL_WORKERS,
    request_interval_seconds: float | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> dict[str, Any]:
    """拉取经验分享列表与每篇详情，返回可交给 build_experience_dataset 的原始结果。"""

    adapter = BaoyanwangExperienceClient(
        settings=settings,
        client=client,
        transport=transport,
        request_interval_seconds=request_interval_seconds,
    )
    try:
        if progress_callback:
            progress_callback("list", 0, 0)
        listing = adapter.fetch_article_list(max_articles=max_articles)
        articles = listing["articles"]
        total = max(1, len(articles))
        if progress_callback:
            progress_callback("detail", 0, total)
        details: dict[str, dict[str, Any]] = {}
        failed_details: list[dict[str, Any]] = []
        worker_count = max(1, min(6, int(detail_workers or 1)))

        def _one(row: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
            article_id = row.get("id")
            try:
                return row, adapter.fetch_article_detail(article_id), None
            except BaoyanwangError as exc:
                return row, None, {"article_id": str(article_id), "title": _article_title(row), "error_code": exc.code, "error_message": _redact(exc.message)}

        if worker_count == 1:
            for index, row in enumerate(articles, start=1):
                row2, detail, failure = _one(row)
                if isinstance(detail, dict):
                    details[str(row2.get("id"))] = detail
                elif failure:
                    failed_details.append(failure)
                if progress_callback and (index % 5 == 0 or index == len(articles)):
                    progress_callback("detail", index, total)
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = [pool.submit(_one, row) for row in articles]
                completed = 0
                for future in as_completed(futures):
                    completed += 1
                    row, detail, failure = future.result()
                    if isinstance(detail, dict):
                        details[str(row.get("id"))] = detail
                    elif failure:
                        failed_details.append(failure)
                    if progress_callback and (completed % 5 == 0 or completed == len(articles)):
                        progress_callback("detail", completed, total)
        if articles and not details:
            raise BaoyanwangError("parse_error", "保研网经验分享文章详情全部读取失败")
        if progress_callback:
            progress_callback("parse", len(articles), total)
        return {"articles": articles, "details": details, "failed_details": failed_details, "list_total": int(listing.get("total") or len(articles))}
    finally:
        adapter.close()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    with EXPERIENCE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)


def merge_sync_dataset(dataset: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    """把本次同步结果与旧文件合并，保留人工编辑与下架/隐藏抑制，不把人工下架条目重新发布。

    - 旧条目 ``manual_override=True``（或 ``created_by='admin'``）：保留人工字段与展示状态；同步再次发现同 URL
      时以人工字段优先，仅补齐人工条目为空的辅助字段；
    - 旧条目 ``display_status`` 为 ``hidden``/``offline`` 或存在 ``deleted_at``：作为抑制列表保留，不被同步复活；
    - 其他非人工同步条目由本次同步结果替换；旧人工新增但本次未发现的条目继续保留。
    """

    merged_dataset = dict(dataset or {})
    new_items = [dict(item) for item in (merged_dataset.get("items") or []) if isinstance(item, dict)]
    previous_items = [
        item for item in ((previous or {}).get("items") or []) if isinstance(item, dict)
    ] if isinstance(previous, dict) else []
    if not previous_items:
        merged_dataset["items"] = new_items
        return merged_dataset

    def _canon(item: dict[str, Any]) -> str:
        url = canonicalize_external_url(item.get("url"))
        return url or str(item.get("url") or "").strip().lower()

    previous_by_url: dict[str, dict[str, Any]] = {}
    for raw in previous_items:
        key = _canon(raw)
        if key:
            previous_by_url[key] = raw

    result_items: list[dict[str, Any]] = []
    consumed: set[str] = set()
    for item in new_items:
        key = _canon(item)
        prev = previous_by_url.get(key) if key else None
        if prev is None:
            result_items.append(item)
            if key:
                consumed.add(key)
            continue
        prev_status = str(prev.get("display_status") or "visible").strip() or "visible"
        prev_manual = bool(prev.get("manual_override")) or prev.get("created_by") == "admin"
        suppressed = prev_status in {"hidden", "offline"} or bool(prev.get("deleted_at"))
        if prev_manual or suppressed:
            merged = dict(item)
            for field, value in prev.items():
                if value not in (None, "", [], {}):
                    merged[field] = value
            merged["display_status"] = prev_status
            merged["manual_override"] = prev_manual or suppressed
            if prev.get("deleted_at"):
                merged["deleted_at"] = prev["deleted_at"]
            result_items.append(merged)
        else:
            result_items.append(item)
        if key:
            consumed.add(key)

    for key, prev in previous_by_url.items():
        if key in consumed:
            continue
        prev_status = str(prev.get("display_status") or "visible").strip() or "visible"
        prev_manual = bool(prev.get("manual_override")) or prev.get("created_by") == "admin"
        if prev_manual or prev_status in {"hidden", "offline"} or prev.get("deleted_at"):
            result_items.append(dict(prev))

    merged_dataset["items"] = result_items
    return merged_dataset


def sync_experience_links(
    *,
    output_path: Path | str | None = None,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    max_articles: int | None = None,
    detail_workers: int = _DETAIL_WORKERS,
    request_interval_seconds: float | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
    collected_at: datetime | None = None,
) -> dict[str, Any]:
    """执行一次经验分享外链同步并原子写入 experience_links.json；失败保留旧文件。"""

    payload = fetch_experience_payload(
        settings,
        client=client,
        transport=transport,
        max_articles=max_articles,
        detail_workers=detail_workers,
        request_interval_seconds=request_interval_seconds,
        progress_callback=progress_callback,
    )
    dataset = build_experience_dataset(payload, collected_at=collected_at or _now(), list_url=EXPERIENCE_LIST_URL)
    if not dataset.get("items"):
        raise BaoyanwangError("parse_error", "未从保研网经验分享文章中发现可展示的外部链接，已保留旧数据")
    target = Path(output_path) if output_path is not None else experience_links_path(settings)
    with EXPERIENCE_LOCK:
        previous = read_experience_dataset(target)
        merged_dataset = merge_sync_dataset(dataset, previous)
        _atomic_write_json(target, merged_dataset)
    if progress_callback:
        progress_callback("write", len(merged_dataset.get("items") or []), len(payload.get("articles") or []))
    return merged_dataset


_EXPERIENCE_CACHE_LOCK = threading.Lock()
_EXPERIENCE_FILL_LOCK = threading.Lock()
_EXPERIENCE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_EXPERIENCE_CACHE_MAX = 8
_PUBLIC_ITEMS_CACHE: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
_PUBLIC_ITEMS_CACHE_MAX = 8


def _experience_file_key(target: Path) -> tuple[Any, ...]:
    """文件缓存键：路径 + 设备/inode + mtime_ns + size，原子替换与内容变更都能立即失效。"""

    try:
        stat = target.stat()
        return (str(target), stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (str(target), None, None, None, None)


def experience_cache_token() -> tuple[Any, ...]:
    """返回当前默认经验分享数据集文件状态标识，供响应缓存键使用。"""

    return _experience_file_key(experience_links_path())


def read_experience_dataset(path: Path | str | None = None, settings: Settings | None = None) -> dict[str, Any]:
    """读取经验分享数据集：按文件状态缓存解析结果并返回共享只读对象，避免每请求重复读取解析大 JSON。

    调用方若需修改数据集，必须自行深拷贝（运营写入路径 `experience_link_service._load_locked` 已处理）。
    """

    target = Path(path) if path is not None else experience_links_path(settings)
    cache_key = _experience_file_key(target)
    with _EXPERIENCE_CACHE_LOCK:
        cached = _EXPERIENCE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    with _EXPERIENCE_FILL_LOCK:
        with _EXPERIENCE_CACHE_LOCK:
            cached = _EXPERIENCE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {"schema_version": "1.0", "items": [], "stats": {}, "gaps": []}
        if not isinstance(raw, dict):
            raw = {"schema_version": "1.0", "items": [], "stats": {}, "gaps": []}
        if not isinstance(raw.get("items"), list):
            raw["items"] = []
        if not isinstance(raw.get("stats"), dict):
            raw["stats"] = {}
        if not isinstance(raw.get("gaps"), list):
            raw["gaps"] = []
        with _EXPERIENCE_CACHE_LOCK:
            if len(_EXPERIENCE_CACHE) >= _EXPERIENCE_CACHE_MAX:
                _EXPERIENCE_CACHE.clear()
            _EXPERIENCE_CACHE[cache_key] = raw
        return raw


def _compute_public_experience_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        display_status = str(raw.get("display_status") or "visible").strip() or "visible"
        if display_status != "visible" or raw.get("deleted_at"):
            continue
        url = canonicalize_external_url(raw.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        item = dict(raw)
        for field in _ADMIN_ONLY_ITEM_FIELDS:
            item.pop(field, None)
        item["url"] = url
        if isinstance(item.get("related_articles"), list):
            item["related_articles"] = []
        item["source_name"] = str(item.get("source_name") or _source_name_for_host((urlparse(url).hostname or "").lower()))
        item["discovered_via"] = str(item.get("discovered_via") or "保研信息网")
        items.append(item)
    return items


def public_experience_items(dataset: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回可供公开 API/前端展示的经验分享条目：仅保留可见且未删除的外部 http(s) 目标链接。

    未传入 dataset 时按默认文件状态缓存规范化公开条目列表，避免每请求对全部条目做 URL 归一与拷贝。
    """

    if isinstance(dataset, dict):
        return _compute_public_experience_items(dataset)
    target = experience_links_path()
    cache_key = _experience_file_key(target)
    with _EXPERIENCE_CACHE_LOCK:
        cached = _PUBLIC_ITEMS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    data = read_experience_dataset(target)
    items = _compute_public_experience_items(data)
    with _EXPERIENCE_CACHE_LOCK:
        if len(_PUBLIC_ITEMS_CACHE) >= _PUBLIC_ITEMS_CACHE_MAX:
            _PUBLIC_ITEMS_CACHE.clear()
        _PUBLIC_ITEMS_CACHE[cache_key] = items
    return items

def _serialize_run(run: ExperienceSyncRun) -> dict[str, Any]:
    gaps = run.gaps_json if isinstance(run.gaps_json, list) else []
    stats = run.stats_json if isinstance(run.stats_json, dict) else {}
    return {
        "id": run.id,
        "run_id": run.id,
        "status": run.status,
        "progress_percent": int(run.progress_percent or 0),
        "current_stage": run.current_stage,
        "articles_total": int(run.articles_total or 0),
        "articles_scanned": int(run.articles_scanned or 0),
        "articles_with_links": int(run.articles_with_links or 0),
        "links_published": int(run.links_published or 0),
        "links_skipped": int(run.links_skipped or 0),
        "gaps_count": int(run.gaps_count or 0),
        "summary": _redact(run.summary),
        "error_code": run.error_code,
        "error_message": _redact(run.error_message),
        "stats": stats,
        "gaps": gaps[:50],
        "gaps_total": len(gaps),
        "operator_admin_id": run.operator_admin_id,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "created_at": _iso(run.created_at),
        "updated_at": _iso(run.updated_at),
    }


def _audit(
    db: Session,
    action: str,
    admin_id: str | None,
    username: str | None,
    *,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    audit_service.write_audit(
        db,
        action,
        actor_type="admin" if admin_id else "system",
        actor_id=admin_id,
        actor_username=username,
        target_type="experience_sync_run",
        target_id=target_id,
        detail=detail or {},
    )


def _active_runs(db: Session) -> list[ExperienceSyncRun]:
    return list(
        db.scalars(
            select(ExperienceSyncRun)
            .where(ExperienceSyncRun.status.in_(("pending", "running")))
            .order_by(ExperienceSyncRun.created_at.desc())
        ).all()
    )


def expire_stale_runs(db: Session, *, older_than_minutes: int = 120) -> int:
    """把异常中断遗留的长时间运行任务标记为失败，避免阻塞后续同步。"""

    now = _now()
    changed = 0
    for run in _active_runs(db):
        created = run.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created is None or (now - created).total_seconds() < older_than_minutes * 60:
            continue
        run.status = "failed"
        run.current_stage = "failed"
        run.error_code = "interrupted"
        run.error_message = "任务超过 120 分钟未结束，已标记为失败，可重新同步"
        run.finished_at = now
        changed += 1
    if changed:
        db.commit()
    return changed


def get_experience_meta(db: Session) -> dict[str, Any]:
    """运营控制台经验分享同步概览：公开数据集统计、最近任务与缺口摘要。"""

    expire_stale_runs(db)
    latest = db.scalar(select(ExperienceSyncRun).order_by(ExperienceSyncRun.created_at.desc()).limit(1))
    dataset = read_experience_dataset()
    items = public_experience_items(dataset)
    stats = dataset.get("stats") if isinstance(dataset.get("stats"), dict) else {}
    gaps = dataset.get("gaps") if isinstance(dataset.get("gaps"), list) else []
    gap_summary: dict[str, int] = {}
    for gap in gaps:
        if isinstance(gap, dict):
            reason = str(gap.get("reason") or "unknown")
            gap_summary[reason] = gap_summary.get(reason, 0) + 1
    return {
        "enabled": True,
        "list_url": EXPERIENCE_LIST_URL,
        "updated_at": dataset.get("updated_at"),
        "collected_at": dataset.get("collected_at"),
        "records": len(items),
        "stats": stats,
        "gaps_total": len(gaps),
        "gap_summary": gap_summary,
        "sample_gaps": [gap for gap in gaps if isinstance(gap, dict)][:20],
        "last_run": _serialize_run(latest) if latest is not None else None,
        "method_note": "规则模式：读取保研信息网公开“经验分享”文章，提取文章正文中指向非保研信息网的外部链接并按 URL 去重；无外链文章只记录缺口，不编造链接。无需登录，不需要大模型。",
        "ai_required": False,
    }


def create_run(db: Session, *, admin: Any, max_articles: int | None = None) -> dict[str, Any]:
    """创建经验分享外链同步任务；同一时刻仅允许一个任务运行。"""

    expire_stale_runs(db)
    if _active_runs(db):
        raise AppError(409, "experience_sync_in_progress", "已有经验分享外链同步任务正在运行，请等待完成后再试")
    run_id = new_id()
    if not _try_acquire_slot(run_id):
        raise AppError(409, "experience_sync_in_progress", "已有经验分享外链同步任务正在运行，请等待完成后再试")
    now = utcnow()
    run = ExperienceSyncRun(
        id=run_id,
        status="pending",
        operator_admin_id=str(getattr(admin, "id", "") or "") or None,
        current_stage="prepare",
        progress_percent=0,
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    try:
        _audit(
            db,
            audit_service.ACTION_EXPERIENCE_SYNC_START,
            getattr(admin, "id", None),
            getattr(admin, "username", None),
            target_id=run_id,
            detail={"run_id": run_id, "max_articles": max_articles, "mode": "rule"},
        )
        db.commit()
    except Exception:
        db.rollback()
        _release_slot(run_id)
        raise
    return {
        "run_id": run_id,
        "status": "pending",
        "progress_percent": 0,
        "current_stage": "prepare",
        "max_articles": max_articles,
    }


def _update_run_progress(run_id: str, stage: str, processed: int, total: int) -> None:
    session = get_session_factory()()
    try:
        run = session.get(ExperienceSyncRun, run_id)
        if run is None:
            return
        run.status = "running"
        run.current_stage = stage
        run.articles_total = max(int(total or 0), int(run.articles_total or 0))
        if stage == "detail":
            run.articles_scanned = int(processed or 0)
            denominator = max(1, int(total or 0))
            run.progress_percent = min(90, 5 + int(85 * min(run.articles_scanned, denominator) / denominator))
        elif stage == "list":
            run.progress_percent = max(int(run.progress_percent or 0), 5)
        elif stage == "parse":
            run.articles_scanned = int(processed or 0)
            run.progress_percent = max(int(run.progress_percent or 0), 92)
        elif stage == "write":
            run.links_published = int(processed or 0)
            run.progress_percent = max(int(run.progress_percent or 0), 97)
        run.updated_at = utcnow()
        session.commit()
    finally:
        session.close()


def execute_run(
    run_id: str,
    *,
    max_articles: int | None = None,
    output_path: Path | str | None = None,
    client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    detail_workers: int = _DETAIL_WORKERS,
    request_interval_seconds: float | None = None,
    settings: Settings | None = None,
) -> None:
    """后台执行同步并记录进度；失败时保留旧文件，不抛出未处理异常。"""

    session = get_session_factory()()
    try:
        run = session.get(ExperienceSyncRun, run_id)
        if run is None:
            return
        run.status = "running"
        run.current_stage = "list"
        run.started_at = utcnow()
        run.updated_at = utcnow()
        session.commit()
        try:
            def on_progress(stage: str, processed: int, total: int) -> None:
                _update_run_progress(run_id, stage, processed, total)

            dataset = sync_experience_links(
                output_path=output_path,
                settings=settings,
                client=client,
                transport=transport,
                max_articles=max_articles,
                detail_workers=detail_workers,
                request_interval_seconds=request_interval_seconds,
                progress_callback=on_progress,
            )
            stats = dataset.get("stats") or {}
            current = session.get(ExperienceSyncRun, run_id)
            if current is None:
                return
            current.status = "success"
            current.current_stage = "finished"
            current.progress_percent = 100
            current.articles_total = int(stats.get("articles_total") or 0)
            current.articles_scanned = int(stats.get("articles_scanned") or 0)
            current.articles_with_links = int(stats.get("articles_with_external_links") or 0)
            current.links_published = int(stats.get("links_published") or 0)
            current.links_skipped = (
                int(stats.get("links_skipped_promotional") or 0)
                + int(stats.get("links_skipped_internal") or 0)
                + int(stats.get("links_skipped_invalid") or 0)
            )
            current.gaps_count = int(stats.get("gaps_total") or 0)
            current.summary = (
                f"同步成功：扫描 {current.articles_scanned} 篇经验分享文章，发布 {current.links_published} 条外部链接；"
                f"{current.gaps_count} 条缺口已记录，旧数据已原子替换。"
            )
            current.stats_json = stats
            current.gaps_json = dataset.get("gaps") or []
            current.error_code = None
            current.error_message = None
            current.finished_at = utcnow()
            current.updated_at = utcnow()
            _audit(
                session,
                audit_service.ACTION_EXPERIENCE_SYNC_FINISH,
                current.operator_admin_id,
                None,
                target_id=run_id,
                detail={
                    "run_id": run_id,
                    "status": "success",
                    "articles_scanned": current.articles_scanned,
                    "links_published": current.links_published,
                    "gaps_count": current.gaps_count,
                },
            )
            session.commit()
        except BaoyanwangError as exc:
            session.rollback()
            current = session.get(ExperienceSyncRun, run_id)
            if current is not None:
                current.status = "failed"
                current.current_stage = "failed"
                current.error_code = exc.code
                current.error_message = _redact(exc.message) or "经验分享外链同步失败"
                current.summary = "同步失败，旧数据已保留"
                current.finished_at = utcnow()
                current.updated_at = utcnow()
                _audit(
                    session,
                    audit_service.ACTION_EXPERIENCE_SYNC_FINISH,
                    current.operator_admin_id,
                    None,
                    target_id=run_id,
                    detail={"run_id": run_id, "status": "failed", "error_code": exc.code},
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("经验分享外链同步失败")
            session.rollback()
            current = session.get(ExperienceSyncRun, run_id)
            if current is not None:
                current.status = "failed"
                current.current_stage = "failed"
                current.error_code = "sync_failed"
                current.error_message = "经验分享外链同步失败，旧数据已保留"
                current.summary = "同步失败，旧数据已保留"
                current.finished_at = utcnow()
                current.updated_at = utcnow()
                _audit(
                    session,
                    audit_service.ACTION_EXPERIENCE_SYNC_FINISH,
                    current.operator_admin_id,
                    None,
                    target_id=run_id,
                    detail={"run_id": run_id, "status": "failed", "error_code": "sync_failed"},
                )
                session.commit()
    finally:
        session.close()
        _release_slot(run_id)


def get_run(db: Session, run_id: str) -> dict[str, Any]:
    run = db.get(ExperienceSyncRun, run_id)
    if run is None:
        raise AppError(404, "experience_sync_run_not_found", "经验分享同步任务不存在")
    return {"run": _serialize_run(run)}


def list_runs(db: Session, *, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    expire_stale_runs(db)
    rows = list(db.scalars(select(ExperienceSyncRun).order_by(ExperienceSyncRun.created_at.desc())).all())
    total = len(rows)
    start = max(0, (page - 1) * page_size)
    return {"items": [_serialize_run(row) for row in rows[start : start + page_size]], "total": total, "page": page, "page_size": page_size}