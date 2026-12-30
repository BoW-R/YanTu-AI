"""套磁导师公开主页补全：知识库缺少研究方向时，只读抓取用户填写的官方主页并提取公开信息。

约束：
- 仅访问 official_domains.json 白名单内的官方域名；
- 遵守 robots.txt，单站点限速 >=1 秒，超时/重试/内容类型校验复用 SafeFetcher；
- 静态解析规则失败时才可选调用现有大模型配置，输出必须为固定 JSON schema 且保留原文证据；
- 模型结果不直接发布，仅用于本次草稿并在响应 warnings 中提示核对。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.core.config import Settings
from app.services.mentor_sync.fetcher import SafeFetcher
from app.services.mentor_sync.targets import host_allowed, official_hosts
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.email.mentor_homepage")

_MAX_RESULT_CHARS = 1200
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_INTEREST_LABELS = (
    "研究方向", "研究领域", "研究兴趣", "主要研究方向", "主要研究领域",
    "Research Interests", "Research Interest", "Research Areas",
)
_BIO_LABELS = ("个人简介", "个人介绍", "个人履历", "简介", "Biography", "About Me")
_SECTION_STOP_LABELS = (
    "教育经历", "工作经历", "教学", "课程", "论文", "发表论文", "代表论文",
    "科研项目", "主持项目", "获奖", "荣誉", "招生", "联系方式", "Contact",
)


def _clean_text(value: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def extract_homepage_facts(html: str, *, url: str = "", expected_name: str | None = None) -> dict[str, Any]:
    """从导师个人主页 HTML/文本中用规则抽取公开字段，返回自然语言片段与证据原文。"""

    from app.services.mentor_sync import parsers

    page = parsers.parse_html(html or "")
    text = page.text or ""
    lines = [parsers._clean_text(line) for line in (page.text_lines or []) if parsers._clean_text(line)]
    main_lines = lines
    if expected_name and len(lines) > 30:
        near = [line for line in lines if expected_name in line]
        if near:
            start = max(0, lines.index(near[0]) - 3)
            main_lines = lines[start:start + 120]

    name = _clean_text(expected_name, 80)
    if not name:
        for line in main_lines[:12]:
            if parsers.is_valid_teacher_name(line) and len(line) <= 8:
                name = line
                break

    title: str | None = None
    try:
        title_terms, _context = parsers.extract_profile_title(
            name, text, page.text_lines, main_lines=main_lines, near_lines=main_lines[:30]
        )
        if title_terms:
            title = "、".join(title_terms)
    except Exception:  # noqa: BLE001
        title = None

    interests: list[str] = []
    try:
        interests = parsers.extract_research_interests(text, main_lines=main_lines)
    except Exception:  # noqa: BLE001
        interests = []
    if not interests:
        # 兜底：直接匹配“研究方向：xxx”行，兼容页面字段与标签分行。
        for index, line in enumerate(main_lines):
            for label in _INTEREST_LABELS:
                match = re.search(rf"{re.escape(label)}\s*[：:]\s*(.+)", line, flags=re.IGNORECASE)
                value = match.group(1).strip() if match else ""
                if not value and line.strip().strip("：: ") == label and index + 1 < len(main_lines):
                    value = main_lines[index + 1]
                if value:
                    for item in re.split(r"[、，,；;/|]+", value):
                        item = item.strip("。.;； ")
                        if 1 < len(item) <= 40 and item not in interests:
                            interests.append(item)
                    if interests:
                        break
            if interests:
                break
    interests = [item for item in interests if item][:12]

    public_contact: str | None = None
    try:
        public_contact = parsers.extract_email(text[:4000], page.anchors)
    except Exception:  # noqa: BLE001
        public_contact = None
    if not public_contact:
        email_match = _EMAIL_RE.search(text)
        if email_match:
            public_contact = email_match.group(0)

    bio = ""
    try:
        bio = parsers.extract_bio(text, main_lines=main_lines)
    except Exception:  # noqa: BLE001
        bio = ""
    if not bio:
        # 兜底：取包含研究/方向/项目/论文等关键词的前 2-3 行，避免把导航当简介。
        candidates = [
            line for line in main_lines
            if 12 <= len(line) <= 260
            and any(keyword in line for keyword in ("研究", "方向", "项目", "论文", "人工智能", "机器学习", "教授"))
            and not any(keyword in line for keyword in ("版权所有", "地址", "邮编", "电话", "传真"))
        ]
        bio = " ".join(candidates[:3])[:700]
    bio = _clean_text(bio, 700)

    evidence_parts = [part for part in (bio, title or "", "、".join(interests), public_contact or "") if part]
    evidence_excerpt = "；".join(evidence_parts)[:_MAX_RESULT_CHARS]
    return {
        "name": name or None,
        "title": title,
        "research_interests": interests,
        "public_contact": public_contact,
        "bio": bio,
        "evidence_excerpt": evidence_excerpt,
        "page_title": _clean_text(page.title, 200),
        "source_url": url,
    }


def _parse_llm_json(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _llm_extract_homepage(html: str, *, url: str, expected_name: str | None, settings: Settings) -> dict[str, Any] | None:
    """规则解析失败时可选调用现有大模型配置；未配置或失败返回 None，不阻塞邮件生成。"""

    if not getattr(settings, "llm_configured", False):
        return None
    from app.services.crawl_verification_service import extract_text_from_body

    _title, text = extract_text_from_body((html or "").encode("utf-8", errors="ignore"), "text/html")
    if not text:
        return None
    prompt = (
        "请从下列导师个人主页文本中抽取公开信息，只输出严格 JSON 对象，字段："
        "name(string), title(string), research_interests(string数组), public_contact(string), "
        "bio(string，200字以内), evidence(string，必须逐字摘录原文中支持上述字段的片段)。"
        "找不到的字段返回空字符串或空数组，禁止猜测、补全或编造。\n"
        f"导师姓名（如已知）：{expected_name or ''}\n来源URL：{url}\n网页文本：\n{text[:6000]}"
    )
    try:
        from app.llm.base import LLMMessage, LLMRequest
        from app.llm.factory import complete_with_fallback

        request = LLMRequest(
            messages=[
                LLMMessage(role="system", content="你是高校导师公开信息抽取助手，只输出严格 JSON，不得编造。"),
                LLMMessage(role="user", content=prompt),
            ],
            metadata={"feature": "mentor_homepage_extract"},
        )
        result = asyncio.run(complete_with_fallback(request, settings=settings))
        if getattr(result, "degraded", False) or getattr(result, "provider", "") != "openai_compatible":
            return None
        parsed = _parse_llm_json(getattr(result, "content", ""))
        if not parsed:
            return None
        # 规则校验：姓名/字段必须能在原文证据中找到，避免模型编造。
        evidence = _clean_text(parsed.get("evidence"), 1200)
        haystack = re.sub(r"\s+", "", text).lower()
        name = _clean_text(parsed.get("name"), 80)
        if expected_name and name and expected_name not in name and name not in expected_name:
            return None
        if name and re.sub(r"\s+", "", name).lower() not in haystack:
            return None
        title = _clean_text(parsed.get("title"), 120)
        interests_raw = parsed.get("research_interests") or []
        interests = []
        for item in interests_raw if isinstance(interests_raw, list) else []:
            value = _clean_text(item, 80)
            if value and value not in interests and re.sub(r"\s+", "", value).lower() in haystack:
                interests.append(value)
        public_contact = _clean_text(parsed.get("public_contact"), 120)
        if public_contact and not _EMAIL_RE.search(public_contact):
            public_contact = ""
        bio = _clean_text(parsed.get("bio"), 300)
        if evidence:
            # 保留模型给出的原文证据片段；没有证据的摘要不作为可用结果。
            bio = bio if evidence else ""
        return {
            "name": name or expected_name,
            "title": title,
            "research_interests": interests[:12],
            "public_contact": public_contact or None,
            "bio": bio,
            "evidence_excerpt": evidence,
            "page_title": "",
            "source_url": url,
            "llm_used": True,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("导师主页模型抽取失败（%s），保持规则结果", type(exc).__name__)
        return None


def fetch_homepage_profile(
    url: str | None,
    *,
    expected_name: str | None = None,
    settings: Settings | None = None,
    fetcher: SafeFetcher | None = None,
) -> dict[str, Any] | None:
    """抓取并解析导师公开主页；域名不在白名单、robots 禁止或页面失败时返回 None。"""

    target = str(url or "").strip()
    if not target:
        return None
    settings = settings or get_effective_settings()
    allowed = official_hosts(settings)
    if not host_allowed(target, allowed):
        return None
    owned_fetcher = fetcher is None
    active = fetcher or SafeFetcher(settings, allowed_hosts=allowed)
    try:
        result = active.fetch(target, kind="profile")
        if not result.ok or not result.html:
            return None
        facts = extract_homepage_facts(result.html, url=result.final_url or target, expected_name=expected_name)
        if not facts.get("research_interests") and not facts.get("title") and not facts.get("bio"):
            llm_facts = _llm_extract_homepage(result.html, url=result.final_url or target, expected_name=expected_name, settings=settings)
            if llm_facts:
                facts = {**facts, **{k: v for k, v in llm_facts.items() if v}}
        if not facts.get("research_interests") and not facts.get("title") and not facts.get("bio"):
            # 页面没有可用的公开信息（如空壳页）时不返回伪造结果，由调用方记录缺口原因。
            return None
        facts["fetched"] = True
        facts["fetched_url"] = result.final_url or target
        facts["llm_used"] = bool(facts.get("llm_used"))
        return facts
    except Exception as exc:  # noqa: BLE001
        logger.warning("导师公开主页抓取失败（%s）", type(exc).__name__)
        return None
    finally:
        if owned_fetcher:
            active.close()
