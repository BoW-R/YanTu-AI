"""本地关键词/结构化检索。零外部依赖，不访问网络。

数据来源为 `get_loader()` 读取的本地知识快照；政策检索严格学院隔离，招生检索非当年条目标注历史参考。
若需接入其他数据源，只需按 SCHEMA.md 替换/扩展 `KNOWLEDGE_DIR` 下的 JSON 文件，无需修改本模块。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.knowledge.loader import KnowledgeLoader, get_loader
from app.knowledge.mentor_title import clean_mentor_title
from app.knowledge.models import BaseKnowledgeItem, CampItem, MentorItem, PolicyItem, UniversityItem
from app.services.credibility import CREDIBILITY_PRIORITY

_TOKEN_SPLIT = re.compile(r"[\s,，。、;；/|()（）\-_]+")
_CJK = re.compile(r"[一-鿿]+")
# 导师查询专用分隔符：空白、常见中英文标点、括号与连接符（不做中文二字滑窗）
_MENTOR_QUERY_SPLIT = re.compile(r"[\s,，。、;；/|()（）\[\]【】\-_+:：·]+")
_ZERO_WIDTH_RE = re.compile(r"[​‌‍﻿]")


def _normalize(value: str | None) -> str:
    """规范化文本：去除空白与常见分隔符并转小写，用于院校/学院/学科名称宽松匹配。"""

    if not value:
        return ""
    return re.sub(r"[\s·\-_（）()]", "", value).lower()


def _tokens(text: str | None) -> list[str]:
    """将查询文本切分为检索词：按空白与标点拆分，对长度>2 的中文串生成二字滑窗并去重保序。"""

    if not text:
        return []
    tokens: list[str] = []
    for part in _TOKEN_SPLIT.split(text.lower()):
        part = part.strip()
        if not part:
            continue
        tokens.append(part)
        for cjk in _CJK.findall(part):
            if len(cjk) > 2:
                tokens.extend(cjk[i : i + 2] for i in range(len(cjk) - 1))
            elif cjk:
                tokens.append(cjk)
    # 去重保序
    seen: set[str] = set()
    result: list[str] = []
    for token in tokens:
        if token and token not in seen:
            seen.add(token)
            result.append(token)
    return result


def _text_score(text: str, tokens: list[str]) -> float:
    """计算文本与检索词命中分数：长度≥2 的词命中记 2 分，1 字符词命中记 0.5 分。"""

    lowered = text.lower()
    score = 0.0
    for token in tokens:
        if token in lowered:
            score += 2.0 if len(token) >= 2 else 0.5
    return score


def normalize_mentor_query(text: str | None) -> str:
    """导师查询专用归一化：NFKC、去零宽字符、折叠空白并忽略大小写。"""

    if not text:
        return ""
    value = unicodedata.normalize("NFKC", str(text))
    value = _ZERO_WIDTH_RE.sub("", value)
    value = value.replace(" ", " ").replace("　", " ")
    value = re.sub(r"\s+", " ", value).strip()
    return value.casefold()


def tokenize_mentor_query(text: str | None) -> list[str]:
    """导师查询分词：按空白与标点拆分，不做中文二字滑窗（避免“任宏伟”误切“宏伟”）。"""

    normalized = normalize_mentor_query(text)
    if not normalized:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for part in _MENTOR_QUERY_SPLIT.split(normalized):
        token = part.strip()
        if token and token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


def _compact_text(value: Any) -> str:
    """用于导师字段子串匹配的紧凑文本：归一后去除空白与常见分隔符。"""

    text = normalize_mentor_query("" if value is None else str(value))
    return re.sub(r"[\s·\-_（）()\[\]【】:：]+", "", text)


def _mentor_field_values(data: dict[str, Any], wrapped: dict[str, Any] | None = None) -> dict[str, str]:
    """提取导师可检索字段的紧凑文本；title 先清洗占位文案。"""

    wrapped = wrapped or {}
    school = data.get("school")
    name = data.get("name")
    interests = " ".join(str(x) for x in (data.get("research_interests") or []))
    return {
        "name": _compact_text(name),
        "school": _compact_text(school),
        "college": _compact_text(data.get("college")),
        "title": _compact_text(clean_mentor_title(data.get("title"), school=school, name=name)),
        "interests": _compact_text(interests),
        "lab": _compact_text(data.get("lab")),
        "summary": _compact_text(data.get("summary")),
        "notes": _compact_text(data.get("notes")),
        "wrapped_title": _compact_text(
            clean_mentor_title(wrapped.get("title"), school=school, name=name)
            if wrapped.get("title") not in (None, name)
            else wrapped.get("title")
        ),
        "direction": _compact_text(data.get("direction")),
        "recruitment_info": _compact_text(data.get("recruitment_info")),
    }


def score_mentor_fields(
    data: dict[str, Any],
    wrapped: dict[str, Any] | None = None,
    tokens: list[str] | None = None,
    raw_query: str = "",
    research_interests: list[str] | None = None,
    review_texts: list[str] | None = None,
) -> tuple[float, bool]:
    """为单个导师按字段加权打分，返回 ``(score, name_exact)``。

    规则：
    - 查询词按 AND 语义全部命中至少一个可检索字段；不做中文二字滑窗；
    - 单字词仅匹配姓名/学校/学院（低权重），不对全字段泛命中；
    - 姓名精确 > 前缀 > 包含；学校/学院/方向/职称/摘要/风评依次降低权重；
    - 风评文本仅在调用方传入去重后的 ``review_texts`` 时参与匹配。
    """

    fields = _mentor_field_values(data, wrapped)
    review_compacts = [_compact_text(text) for text in (review_texts or []) if _compact_text(text)]
    query_compact = _compact_text(raw_query) if raw_query else ""
    token_list = [t for t in (tokens or []) if _compact_text(t)]
    compact_tokens = [(_compact_text(t) or t) for t in token_list]
    interest_list = [item for item in (research_interests or []) if str(item or "").strip()]

    score = 0.0
    name_exact = False

    def _match_token(token: str) -> bool:
        single = len(token) <= 1
        if fields["name"] and token == fields["name"]:
            return True
        if fields["name"] and token in fields["name"]:
            return True
        if fields["school"] and token in fields["school"]:
            return True
        if fields["college"] and token in fields["college"]:
            return True
        if single:
            return False
        for key in ("title", "interests", "lab", "summary", "notes", "wrapped_title", "direction", "recruitment_info"):
            if fields[key] and token in fields[key]:
                return True
        return any(token in text for text in review_compacts)

    matched_tokens: list[str] = []
    for token in compact_tokens:
        if not _match_token(token):
            return 0.0, False
        matched_tokens.append(token)

    if query_compact:
        if fields["name"] and query_compact == fields["name"]:
            score += 150.0
            name_exact = True
        elif fields["name"] and fields["name"].startswith(query_compact):
            score += 70.0
        elif fields["name"] and query_compact in fields["name"]:
            score += 40.0

    for token in matched_tokens:
        single = len(token) <= 1
        if fields["name"] and token in fields["name"]:
            if fields["name"] == token:
                continue
            score += 15.0 if single else 26.0
        if fields["school"] and token in fields["school"]:
            score += 18.0 if single else 30.0
        if fields["college"] and token in fields["college"]:
            score += 14.0 if single else 22.0
        if single:
            continue
        for key, weight in (
            ("title", 12.0), ("interests", 10.0), ("lab", 8.0), ("summary", 6.0),
            ("notes", 5.0), ("wrapped_title", 6.0), ("direction", 8.0), ("recruitment_info", 4.0),
        ):
            if fields[key] and token in fields[key]:
                score += weight
        if any(token in text for text in review_compacts):
            score += 8.0

    if query_compact and len(query_compact) >= 2:
        combined = "".join(
            fields[key] for key in ("name", "school", "college", "title", "interests", "lab", "summary", "notes", "direction", "wrapped_title")
        )
        if query_compact in combined or any(query_compact in text for text in review_compacts):
            score += 20.0

    interest_hit = False
    if interest_list:
        interest_fields = " ".join(
            [
                fields["interests"], fields["title"], fields["lab"], fields["summary"],
                fields["direction"], fields["name"], fields["college"], fields["school"],
            ]
        )
        for interest in interest_list:
            interest_compact = _compact_text(interest)
            if not interest_compact:
                continue
            if interest_compact in interest_fields or interest_compact in fields["interests"]:
                score += 4.0
                interest_hit = True
    # q 为空但指定研究兴趣时，保留原结构化过滤语义：至少命中一个兴趣才返回
    if not matched_tokens and interest_list:
        if not interest_hit:
            return 0.0, False
        score += 1.0

    if not matched_tokens and not interest_list and not query_compact:
        return 0.0, False
    if not matched_tokens and interest_list and not interest_hit:
        return 0.0, False
    if matched_tokens and score <= 0:
        return 0.0, False
    return score, name_exact


def _indexed_search_text(loader: KnowledgeLoader | None, item: BaseKnowledgeItem) -> str:
    """优先读取加载时预构建的检索文本索引；手工构造/注入的 loader 缺失索引时回退实时计算。"""

    if loader is not None:
        text = getattr(loader, "search_text_index", {}).get(getattr(item, "id", ""))
        if text is not None:
            return text
    return _item_search_text(item)


def _indexed_norm(loader: KnowledgeLoader | None, item: BaseKnowledgeItem, attr: str, raw: str | None = None) -> str:
    """优先读取预归一字段（school/college/region/research_interests），缺失时回退 `_normalize`。"""

    if loader is not None:
        cached = getattr(loader, "normalized_index", {}).get(getattr(item, "id", ""))
        if cached is not None and attr in cached:
            return cached[attr]
    if raw is not None:
        return _normalize(raw)
    value = getattr(item, attr, None)
    if isinstance(value, list):
        return _normalize(" ".join(str(x) for x in value))
    return _normalize(value)


def _item_search_text(item: BaseKnowledgeItem) -> str:
    """提取知识条目可用于检索的文本：合并 title、confidence_note、tags 与摘要/学院/研究方向等字段。"""

    parts = [item.title, item.confidence_note, " ".join(item.tags)]
    data = item.model_dump()
    for key in (
        "summary", "document_title", "school", "college", "major", "requirements_text",
        "name", "lab", "title", "region", "research_interests", "research_directions",
        "majors", "clauses", "colleges", "tier_tags",
    ):
        value = data.get(key)
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            parts.append(" ".join(str(v) for v in value if isinstance(v, (str, int))))
        elif isinstance(value, dict):
            parts.append(" ".join(str(v) for v in value.values() if isinstance(v, str)))
    return " ".join(parts)


def _sort_key(score: float, year_match: int, item: BaseKnowledgeItem) -> tuple:
    """统一排序键：优先年份匹配、其次可信度优先级、再按相关度分数与适用年份倒序。"""

    return (
        -year_match,
        CREDIBILITY_PRIORITY.get(item.credibility, 99),
        -score,
        -(item.applicable_year or 0),
    )


def retrieve_policies(
    *,
    college: str | None = None,
    year: int | None = None,
    question: str | None = None,
    school: str | None = "苏州大学",
    limit: int = 5,
    loader: KnowledgeLoader | None = None,
) -> list[dict[str, Any]]:
    """政策检索：按学校、学院与年份过滤并打分，**严格学院隔离**——指定学院时仅返回校级+同学院条目，

    未指定学院时仅返回校级文件；返回按可信度/年份/相关度排序的统一包装列表。
    """

    loader = loader or get_loader()
    current_year = get_settings().resolved_current_year
    target_year = year or current_year
    tokens = _tokens(question)
    college_norm = _normalize(college)
    school_norm = _normalize(school)

    scored: list[tuple[float, int, BaseKnowledgeItem]] = []
    for item in loader.datasets["policies"]:
        if not isinstance(item, PolicyItem):
            continue
        if (item.model_extra or {}).get("hidden"):
            continue
        if school_norm and school_norm not in _indexed_norm(loader, item, "school"):
            continue
        if college_norm:
            same_college = item.scope == "college" and college_norm in _indexed_norm(loader, item, "college")
            is_school_scope = item.scope == "school"
            if not (same_college or is_school_scope):
                continue
        else:
            # 学院隔离：未明确学院时只返回校级文件，不混入任何学院细则
            if item.scope != "school":
                continue
        score = _text_score(_indexed_search_text(loader, item), tokens)
        if college_norm and item.scope == "college":
            score += 4.0
        year_match = 1 if item.policy_year == target_year or item.applicable_year == target_year else 0
        scored.append((score, year_match, item))

    scored.sort(key=lambda entry: _sort_key(entry[0], entry[1], entry[2]))
    return [loader.wrap(item, "policy") for _score, _ym, item in scored[:limit]]


def _policy_year_value(item: PolicyItem) -> int | None:
    """返回政策条目的适用年份口径：优先 applicable_year，缺失回退 policy_year。"""

    if item.applicable_year is not None:
        return int(item.applicable_year)
    try:
        return int(item.policy_year) if item.policy_year is not None else None
    except (TypeError, ValueError):
        return None


def _name_variants(value: str | None) -> set[str]:
    """拆分学院名称别名：去空白/标点归一，支持顿号并列与括号内二级学院名。"""

    text = str(value or "").strip()
    if not text:
        return set()
    parts = re.split(r"[、，,;；/]+", text)
    parts.extend(re.findall(r"[（(]([^（）()]+)[)）]", text))
    stripped = re.sub(r"[（(][^（）()]*[)）]", "", text)
    parts.append(stripped)
    variants = {_normalize(part) for part in parts if _normalize(part)}
    full = _normalize(text)
    if full:
        variants.add(full)
    return variants


def _college_matches(policy_college: str | None, target_college: str | None) -> bool:
    """学院严格隔离匹配：只接受规范化后同名/并列/括号别名，不跨学院互相替代。"""

    target = _name_variants(target_college)
    if not target:
        return False
    return bool(target & _name_variants(policy_college))


def _school_matches(policy_school: str | None, target_school: str | None) -> bool:
    """学校名称宽松匹配：规范化后相等或互相包含（兼容校区后缀写法）。"""

    left = _normalize(policy_school)
    right = _normalize(target_school)
    if not left or not right:
        return False
    return left == right or left in right or right in left


def retrieve_college_policies(
    *,
    school: str | None,
    college: str | None,
    target_year: int | None = None,
    loader: KnowledgeLoader | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """按「学校+学院」检索当年或去年学院推免政策，并显式返回缺口状态。

    年份窗口为 `{T, T-1}`（T 默认 `resolved_current_year`）；仅接受 `scope=college`
    且学校与学院严格匹配的条目，校级政策单独返回不冒充学院条件；窗口外学院政策
    单独返回供缺口说明，不作为当前政策使用。
    """

    loader = loader or get_loader()
    current_year = int(target_year or get_settings().resolved_current_year)
    window = (current_year, current_year - 1)
    in_window: list[tuple[tuple[Any, ...], PolicyItem]] = []
    out_of_window: list[tuple[tuple[Any, ...], PolicyItem]] = []
    school_window: list[tuple[tuple[Any, ...], PolicyItem]] = []

    for item in loader.datasets["policies"]:
        if not isinstance(item, PolicyItem):
            continue
        if (item.model_extra or {}).get("hidden"):
            continue
        if not _school_matches(item.school, school):
            continue
        year_value = _policy_year_value(item)
        in_range = year_value in window
        year_rank = 0 if year_value == current_year else (1 if year_value == current_year - 1 else 9)
        credibility_rank = CREDIBILITY_PRIORITY.get(item.credibility, 99)
        sort_key = (year_rank, credibility_rank, -(year_value or 0), -(item.policy_year or 0), item.id)
        if item.scope == "school":
            if in_range:
                school_window.append((sort_key, item))
            continue
        if not college or not _college_matches(item.college, college):
            continue
        if in_range:
            in_window.append((sort_key, item))
        else:
            out_of_window.append((sort_key, item))

    in_window.sort(key=lambda pair: pair[0])
    out_of_window.sort(key=lambda pair: (pair[0][1], pair[0][2], pair[0][3], pair[0][4]))
    school_window.sort(key=lambda pair: pair[0])

    policies = [loader.wrap(item, "policy") for _key, item in in_window[:limit]]
    school_policies = [loader.wrap(item, "policy") for _key, item in school_window[:limit]]
    out_window_wrapped = [loader.wrap(item, "policy") for _key, item in out_of_window[:limit]]
    if policies:
        status = "matched"
    elif out_window_wrapped:
        status = "out_of_window"
    elif school_policies:
        status = "school_only"
    else:
        status = "missing_college_policy"
    return {
        "school": school,
        "college": college,
        "target_year": current_year,
        "window_years": list(window),
        "status": status,
        "policies": policies,
        "school_policies": school_policies,
        "out_of_window": out_window_wrapped,
    }


def search_camps(
    *,
    type: str | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    year: int | None = None,
    keyword: str | None = None,
    deadline_after: str | None = None,
    limit: int = 20,
    loader: KnowledgeLoader | None = None,
) -> list[tuple[dict[str, Any], float]]:
    """夏令营/预推免检索：支持类型、学校、学院、专业、年份、关键词与报名截止时间过滤，

    按相关度、可信度与年份排序；不访问网络，非当年条目由 loader.wrap 标注历史参考。
    """

    loader = loader or get_loader()
    tokens = _tokens(keyword)
    school_norm = _normalize(school)
    college_norm = _normalize(college)
    major_norm = _normalize(major)
    deadline = _parse_date(deadline_after)

    results: list[tuple[dict[str, Any], float]] = []
    for item in loader.datasets["camps"]:
        if not isinstance(item, CampItem):
            continue
        if (item.model_extra or {}).get("hidden"):
            continue
        if type and item.type != type:
            continue
        search_text = _indexed_search_text(loader, item)
        if school_norm and school_norm not in _indexed_norm(loader, item, "school"):
            continue
        if college_norm and college_norm not in _indexed_norm(loader, item, "college") and college_norm not in search_text.lower():
            continue
        if major_norm:
            major_text = _normalize(" ".join(item.majors) + " " + search_text)
            if major_norm not in major_text:
                continue
        if year is not None and item.applicable_year != year:
            continue
        if deadline is not None:
            end = _parse_date(item.registration_end)
            if end is None or end < deadline:
                continue
        score = _text_score(search_text, tokens) if tokens else 0.0
        if tokens and score <= 0:
            continue
        results.append((loader.wrap(item, "camp"), score))

    results.sort(key=lambda pair: (-pair[1], CREDIBILITY_PRIORITY.get(pair[0]["credibility"], 99), -(pair[0]["applicable_year"] or 0)))
    return results[:limit]


def search_universities(
    *,
    q: str | None = None,
    region: str | None = None,
    interests: list[str] | None = None,
    preferred_schools: list[str] | None = None,
    limit: int = 20,
    loader: KnowledgeLoader | None = None,
) -> list[tuple[dict[str, Any], float]]:
    """院校检索：支持地域过滤、关键词与兴趣方向匹配，并对用户意向院校加分排序。"""

    loader = loader or get_loader()
    tokens = _tokens((q or "") + " " + " ".join(interests or []))
    region_norm = _normalize(region)
    preferred = [_normalize(s) for s in (preferred_schools or []) if s]
    results: list[tuple[dict[str, Any], float]] = []
    for item in loader.datasets["universities"]:
        if not isinstance(item, UniversityItem):
            continue
        if region_norm and region_norm not in _indexed_norm(loader, item, "region"):
            continue
        score = _text_score(_indexed_search_text(loader, item), tokens) if tokens else 0.0
        school_norm = _indexed_norm(loader, item, "school")
        if preferred and any(p in school_norm or school_norm in p for p in preferred):
            score += 6.0
        results.append((loader.wrap(item, "university"), score))
    results.sort(key=lambda pair: (-pair[1], CREDIBILITY_PRIORITY.get(pair[0]["credibility"], 99)))
    return results[:limit]


def search_mentors(
    *,
    school: str | None = None,
    college: str | None = None,
    research_interests: list[str] | None = None,
    q: str | None = None,
    mentor_id: str | None = None,
    limit: int = 20,
    loader: KnowledgeLoader | None = None,
) -> list[tuple[dict[str, Any], float]]:
    """导师检索：支持按导师 id、学校、学院、研究兴趣与关键词过滤并打分排序。

    使用导师专用分词与字段加权打分（不做中文二字滑窗），保持返回结构与既有调用兼容。
    """

    loader = loader or get_loader()
    tokens = tokenize_mentor_query(q)
    school_norm = _normalize(school)
    college_norm = _normalize(college)
    scored: list[tuple[dict[str, Any], float, bool]] = []
    for item in loader.datasets["mentors"]:
        if not isinstance(item, MentorItem):
            continue
        if mentor_id and item.id != mentor_id:
            continue
        if school_norm and school_norm not in _indexed_norm(loader, item, "school"):
            continue
        if college_norm and college_norm not in _indexed_norm(loader, item, "college"):
            continue
        wrapped = loader.wrap(item, "mentor")
        data = wrapped.get("data") or {}
        score, name_exact = score_mentor_fields(
            data,
            wrapped,
            tokens,
            q or "",
            research_interests=research_interests,
        )
        if (tokens or research_interests) and score <= 0:
            continue
        scored.append((wrapped, score, name_exact))
    if tokens or research_interests:
        scored.sort(
            key=lambda entry: (
                -entry[1],
                -int(entry[2]),
                CREDIBILITY_PRIORITY.get(entry[0]["credibility"], 99),
                str(entry[0].get("id") or ""),
            )
        )
    else:
        scored.sort(key=lambda entry: (-entry[1], CREDIBILITY_PRIORITY.get(entry[0]["credibility"], 99)))
    return [(wrapped, score) for wrapped, score, _name_exact in scored[:limit]]


def retrieve_admission_info(
    *,
    loader: KnowledgeLoader | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    keyword: str | None = None,
    year: int | None = None,
    camp_type: str | None = None,
    research_interests: list[str] | None = None,
    mentor_id: str | None = None,
    limit: int = 8,
    include_universities: bool = True,
    include_mentors: bool = True,
) -> list[dict[str, Any]]:
    """综合招生信息检索：合并夏令营、院校与导师三类结果并按分数、可信度与是否当年排序；

    供对话与各项服务统一召回上下文（限定当前用户无关的公共知识数据）。
    """

    loader = loader or get_loader()
    combined: list[tuple[dict[str, Any], float]] = []

    for wrapped, score in search_camps(
        type=camp_type,
        school=school,
        college=college,
        major=major,
        year=year,
        keyword=keyword,
        limit=limit,
        loader=loader,
    ):
        combined.append((wrapped, score + 1.0))

    if include_universities:
        for wrapped, score in search_universities(
            q=" ".join(filter(None, [keyword, major])),
            interests=research_interests,
            preferred_schools=[school] if school else None,
            limit=limit,
            loader=loader,
        ):
            if school and _normalize(school) not in _normalize(wrapped["data"].get("school")):
                continue
            if college:
                text = _normalize(str(wrapped["data"]))
                if _normalize(college) not in text:
                    continue
            combined.append((wrapped, score))

    if include_mentors:
        for wrapped, score in search_mentors(
            school=school,
            college=college,
            research_interests=research_interests,
            q=keyword,
            mentor_id=mentor_id,
            limit=limit,
            loader=loader,
        ):
            combined.append((wrapped, score + (10.0 if mentor_id else 0.0)))

    current_year = get_settings().resolved_current_year
    combined.sort(
        key=lambda pair: (
            -(pair[1]),
            CREDIBILITY_PRIORITY.get(pair[0]["credibility"], 99),
            0 if pair[0]["applicable_year"] == current_year else 1,
        )
    )
    return [wrapped for wrapped, _score in combined[:limit]]


def _parse_date(value: str | None) -> date | None:
    """解析 `YYYY-MM-DD` 日期字符串，非法或空值返回 None。"""

    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None
