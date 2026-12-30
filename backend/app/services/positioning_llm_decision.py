"""定位大模型判定辅助：仅参与方向歧义裁决与政策软条款核对，输出结构化 JSON 并严格校验。

边界：
- 最终分组、硬门槛排除（unmet）、背景五维档位始终由确定性规则控制；
- 模型相对规则最多调整 1 档方向相关度，规则 none 不能直接升为 strong/medium；
- 政策软条款只允许 matched/unknown，永不生成或撤销 unmet，引用必须是条文原文子串；
- 未配置/超时/上游异常/JSON 或校验不通过时按规则结果降级并给出 fallback_reason；
- 进程内线程安全 LRU 缓存（仅缓存校验通过结果），缓存键与日志均不含 API Key 或用户标识。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from app.core.config import Settings
from app.llm.base import LLMMessage, LLMRequest, LLMResult
from app.llm.factory import complete_with_fallback
from app.services import profile_assess_rules
from app.services.positioning_direction import (
    LEVEL_LABELS,
    LEVEL_ORDER,
    VALID_LEVELS,
    compact_text,
    direction_vocabulary,
    evidence_grounded,
    normalize_for_grounding,
    normalize_text,
)
from app.services.runtime_config_service import get_effective_settings

logger = logging.getLogger("yantu.llm")

PROMPT_VERSION = "positioning-decision-v1"
MAX_LLM_DECISION_UNITS = 20
MAX_SOFT_CLAUSES = 40
CACHE_MAX_ENTRIES = 256
CACHE_TTL_SECONDS = 24 * 3600

_FORBIDDEN_KEYS = {"probability", "probabilities", "chance", "chances", "percent", "percentage", "录取概率"}
_FORBIDDEN_TEXT = ("录取概率", "概率", "percent", "probability")
_HARD_CLAUSE_PATTERN = re.compile(
    r"前\s*\d+(?:\.\d+)?\s*%|top\s*\d+%|GPA|绩点|平均学分(?:成绩|绩点)|CET\s*[- ]?[46]|四级|六级|"
    r"不低于\s*\d|达到\s*\d|≥\s*\d|>=\s*\d|\d{3}\s*分",
    re.I,
)

_CACHE_LOCK = threading.Lock()
_CACHE: "OrderedDict[str, tuple[float, dict[str, Any]]]" = OrderedDict()


def clear_llm_decision_cache() -> None:
    """清空模型判定缓存（测试或配置变更时使用）。"""

    with _CACHE_LOCK:
        _CACHE.clear()


def _clock() -> float:
    """当前单调时钟（便于测试注入缓存过期时间）。"""

    return time.monotonic()


def _cache_get(key: str) -> dict[str, Any] | None:
    now = _clock()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if not cached:
            return None
        stored_at, payload = cached
        if now - stored_at > CACHE_TTL_SECONDS:
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        return json.loads(json.dumps(payload, ensure_ascii=False))


def _cache_put(key: str, payload: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (_clock(), json.loads(json.dumps(payload, ensure_ascii=False)))
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX_ENTRIES:
            _CACHE.popitem(last=False)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _cache_key(task: str, settings: Settings, payload: dict[str, Any]) -> str:
    provider = str(settings.llm_provider or "disabled")
    model = str(settings.llm_model or "")
    raw = f"{PROMPT_VERSION}|{task}|{provider}|{model}|{_canonical_json(payload)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _base_result(*, settings: Settings) -> dict[str, Any]:
    configured = bool(settings.llm_configured)
    return {
        "configured": configured,
        "used": False,
        "provider": str(settings.llm_provider) if configured else None,
        "model": (str(settings.llm_model) if configured and settings.llm_model else None),
        "prompt_version": PROMPT_VERSION,
        "fallback_reason": None if configured else "not_configured",
        "cache_hits": 0,
        "validated_units": 0,
        "rejected_units": 0,
        "latency_ms": None,
    }


def _parse_json_object(content: str) -> dict[str, Any] | None:
    text = str(content or "").strip()
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        return None
    candidate = text[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _has_forbidden(value: Any, *, check_percent: bool = True) -> bool:
    """递归检查输出中是否含概率/百分比字段或文案（模型不得输出概率）。"""

    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).strip().lower()
            if key_text in _FORBIDDEN_KEYS or "probability" in key_text or "percent" in key_text or "概率" in key_text:
                return True
            if _has_forbidden(item, check_percent=check_percent):
                return True
        return False
    if isinstance(value, list):
        return any(_has_forbidden(item, check_percent=check_percent) for item in value)
    if isinstance(value, str):
        lowered = value.lower()
        for marker in _FORBIDDEN_TEXT:
            if marker in lowered:
                return True
        if check_percent and "%" in value:
            return True
    return False


def _safe_text(value: Any, limit: int = 120) -> str:
    """脱敏并截断文本：去除邮箱、手机号、身份证号与换行，不含简历原文/个人标识。"""

    text = str(value or "").strip()
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", text)
    text = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "", text)
    text = re.sub(r"(?<!\d)\d{17}[\dXx](?!\d)", "", text)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def build_profile_decision_summary(profile: dict[str, Any] | None) -> dict[str, Any]:
    """构造脱敏结构化用户证据摘要（不含姓名/电话/邮箱/身份证/简历原文）。"""

    if not profile:
        return {
            "has_profile": False,
            "major": None,
            "interests": [],
            "publications": [],
            "research": [],
            "projects_count": 0,
            "competitions": [],
            "english": {"cet4": None, "cet6": None},
            "academic": {"gpa": None, "gpa_scale": None, "rank_percent": None},
            "major_fit": {"band": "unknown", "evidence": []},
        }
    assessment = profile_assess_rules.assess_profile(profile, 1.0)
    major_fit = assessment.get("major_fit") or {}
    publications: list[dict[str, Any]] = []
    for item in (profile.get("publications") or [])[:4]:
        entry = item if isinstance(item, dict) else {"title": str(item)}
        publications.append(
            {
                "title": _safe_text(entry.get("title"), 80),
                "tier": profile_assess_rules.normalize_publication_tier(entry),
                "status": profile_assess_rules._normalize_publication_status(entry),
                "authorship": profile_assess_rules._normalize_authorship(entry),
            }
        )
    research: list[dict[str, Any]] = []
    for item in (profile.get("research_experiences") or [])[:4]:
        if not isinstance(item, dict):
            continue
        depth, _inferred = profile_assess_rules._normalize_depth(item)
        research.append(
            {
                "title": _safe_text(item.get("title") or item.get("name"), 80),
                "depth": depth,
                "summary": _safe_text(
                    item.get("project_intro")
                    or item.get("project_description")
                    or item.get("intro")
                    or item.get("contribution")
                    or item.get("description"),
                    120,
                ),
            }
        )
    competitions: list[dict[str, Any]] = []
    for item in (profile.get("competitions") or [])[:4]:
        entry = item if isinstance(item, dict) else {"name": str(item)}
        competitions.append(
            {
                "name": _safe_text(entry.get("name"), 80),
                "level": _safe_text(entry.get("level"), 40),
                "award": _safe_text(entry.get("award"), 40),
                "scope": profile_assess_rules._competition_scope(entry),
            }
        )
    return {
        "has_profile": True,
        "major": _safe_text(profile.get("major"), 60) or None,
        "interests": [str(item).strip() for item in (profile.get("interests") or []) if str(item).strip()][:6],
        "publications": publications,
        "research": research,
        "projects_count": len(profile.get("projects_internships") or []),
        "competitions": competitions,
        "english": {
            "cet4": profile.get("cet4"),
            "cet6": profile.get("cet6"),
        },
        "academic": {
            "gpa": profile.get("gpa"),
            "gpa_scale": profile.get("gpa_scale"),
            "rank_percent": profile.get("rank_percent"),
        },
        "major_fit": {
            "band": str(major_fit.get("band") or "unknown"),
            "evidence": [_safe_text(item, 140) for item in (major_fit.get("evidence") or [])[:4]],
        },
    }


def _unit_target_text(unit: dict[str, Any]) -> str:
    parts = [str(unit.get("college") or "")]
    parts.extend(str(item) for item in (unit.get("majors") or []))
    parts.extend(str(item) for item in (unit.get("research_areas") or []))
    parts.extend(str(item) for item in (unit.get("mentor_areas") or []))
    return " ".join(part for part in parts if part.strip())


def _sanitize_unit_for_prompt(unit: dict[str, Any]) -> dict[str, Any]:
    return {
        "unit_id": str(unit.get("unit_id") or ""),
        "school": _safe_text(unit.get("school"), 60),
        "college": _safe_text(unit.get("college"), 60),
        "majors": [_safe_text(item, 40) for item in (unit.get("majors") or [])[:8] if _safe_text(item, 40)],
        "research_areas": [_safe_text(item, 40) for item in (unit.get("research_areas") or [])[:12] if _safe_text(item, 40)],
        "mentor_areas": [_safe_text(item, 40) for item in (unit.get("mentor_areas") or [])[:12] if _safe_text(item, 40)],
        "rule_level": str(unit.get("rule_level") or "none"),
    }


def _direction_messages(payload: dict[str, Any]) -> list[LLMMessage]:
    system = (
        "你是保研定位的方向相关度复核助手。只能返回一个 JSON 对象，禁止任何解释性前后缀、禁止 Markdown、"
        "禁止输出录取概率/百分比/分组结论。\n"
        '返回格式：{"units":[{"unit_id":"...","level":"strong|medium|weak|none",'
        '"matched_interest":"输入兴趣方向之一","evidence_terms":["必须出现在该单元目标文本中的原词"],'
        '"reason":"不超过60字的中文短句"}]}\n'
        "规则：1) level 相对 rule_level 最多调整 1 档；2) rule_level=none 时最多改为 weak；"
        "3) 改为 strong 必须用户专业/科研匹配为 strong/good 且证据词属于核心方向词；"
        "4) evidence_terms 必须是该单元公开文本中真实出现的词，不得编造；5) 不得输出 group/recommended/probability。"
    )
    user = "请对以下定位单元做方向相关度复核并返回 JSON：\n" + json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return [LLMMessage(role="system", content=system), LLMMessage(role="user", content=user)]


async def decide_directions(
    *,
    interests: list[str],
    user_alignment: str,
    user_alignment_evidence: list[str] | None,
    units: list[dict[str, Any]],
    settings: Settings | None = None,
    provider: Any | None = None,
) -> dict[str, Any]:
    """调用模型对歧义定位单元做方向相关度复核；校验失败逐项回退规则。"""

    settings = settings or get_effective_settings()
    base = _base_result(settings=settings)
    clean_interests = [str(item).strip() for item in (interests or []) if str(item).strip()]
    if not settings.llm_configured:
        return {**base, "decisions": {}, "task": "positioning_direction"}
    eligible = [
        unit
        for unit in (units or [])
        if str(unit.get("unit_id") or "").strip()
        and str(unit.get("rule_level") or "none") in {"none", "weak", "medium"}
    ]
    if not clean_interests or not eligible:
        return {**base, "decisions": {}, "task": "positioning_direction"}

    selected = eligible[:MAX_LLM_DECISION_UNITS]
    prompt_units = [_sanitize_unit_for_prompt(unit) for unit in selected]
    payload = {
        "interests": clean_interests[:6],
        "user_alignment": str(user_alignment or "unknown"),
        "user_alignment_evidence": [_safe_text(item, 160) for item in (user_alignment_evidence or [])[:4]],
        "units": prompt_units,
    }
    key = _cache_key("positioning_direction", settings, payload)
    cached = _cache_get(key)
    if cached is not None:
        cached["cache_hits"] = int(cached.get("cache_hits") or 0) + 1
        cached["task"] = "positioning_direction"
        return cached

    timeout = float(getattr(settings, "positioning_llm_decision_timeout_seconds", 8.0) or 8.0)
    request = LLMRequest(
        messages=_direction_messages(payload),
        temperature=0.0,
        max_tokens=2048,
        response_format={"type": "json_object"},
        timeout_seconds=timeout,
        max_retries=0,
        metadata={"mode": "positioning_decision", "task": "positioning_direction"},
    )
    started = _clock()
    try:
        result: LLMResult = await complete_with_fallback(request, settings=settings, provider=provider)
    except Exception as exc:  # noqa: BLE001
        logger.warning("定位方向模型调用异常（%s），使用规则结果", type(exc).__name__)
        return {
            **base,
            "used": False,
            "fallback_reason": "upstream_error",
            "decisions": {},
            "task": "positioning_direction",
        }
    latency_ms = max(0, int((_clock() - started) * 1000))
    base["latency_ms"] = latency_ms
    if result.degraded or not result.content.strip():
        reason = result.fallback_reason or "upstream_error"
        logger.warning("定位方向模型判定降级（%s），使用规则结果", reason)
        return {
            **base,
            "used": False,
            "fallback_reason": reason,
            "decisions": {},
            "task": "positioning_direction",
        }
    parsed = _parse_json_object(result.content)
    if not parsed or not isinstance(parsed.get("units"), list):
        logger.warning("定位方向模型输出非合法 JSON，已按规则降级")
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "decisions": {},
            "task": "positioning_direction",
        }
    if any(_has_forbidden(value) for key_name, value in parsed.items() if key_name != "units"):
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "decisions": {},
            "task": "positioning_direction",
        }

    requested = {str(unit["unit_id"]): unit for unit in selected}
    seen_ids: set[str] = set()
    decisions: dict[str, dict[str, Any]] = {}
    rejected = 0
    normalized_interests = {compact_text(item): item for item in clean_interests}
    for raw_item in parsed.get("units") or []:
        if not isinstance(raw_item, dict):
            rejected += 1
            continue
        unit_id = str(raw_item.get("unit_id") or "").strip()
        if not unit_id or unit_id not in requested or unit_id in seen_ids:
            rejected += 1
            continue
        seen_ids.add(unit_id)
        if _has_forbidden({key: value for key, value in raw_item.items() if key not in {"group", "recommended"}}):
            rejected += 1
            continue
        unit = requested[unit_id]
        base_level = str(unit.get("rule_level") or "none")
        proposed = str(raw_item.get("level") or "").strip().lower()
        if proposed not in VALID_LEVELS:
            rejected += 1
            continue
        base_order = LEVEL_ORDER.get(base_level, 0)
        proposed_order = LEVEL_ORDER[proposed]
        if abs(proposed_order - base_order) > 1:
            rejected += 1
            continue
        if base_level == "none" and proposed_order > LEVEL_ORDER["weak"]:
            rejected += 1
            continue
        matched_interest_raw = str(raw_item.get("matched_interest") or "").strip()
        matched_interest = normalized_interests.get(compact_text(matched_interest_raw))
        if not matched_interest and matched_interest_raw:
            vocab_canonical = direction_vocabulary(matched_interest_raw)["canonical"]
            for interest in clean_interests:
                if direction_vocabulary(interest)["canonical"] == vocab_canonical:
                    matched_interest = interest
                    break
        if proposed != "none" and not matched_interest:
            rejected += 1
            continue
        raw_terms = raw_item.get("evidence_terms")
        if raw_terms is None:
            raw_terms = []
        if not isinstance(raw_terms, list):
            rejected += 1
            continue
        target_text = _unit_target_text(unit)
        evidence_terms = [str(term).strip() for term in raw_terms if str(term).strip()][:8]
        if any(not evidence_grounded(term, target_text) for term in evidence_terms):
            rejected += 1
            continue
        if proposed in {"strong", "medium"} and not evidence_terms:
            rejected += 1
            continue
        if proposed == "strong":
            if str(user_alignment or "unknown") not in {"strong", "good"}:
                rejected += 1
                continue
            if not matched_interest or not any(
                evidence_grounded(term, target_text) and _term_in_core(term, matched_interest)
                for term in evidence_terms
            ):
                rejected += 1
                continue
        if base_level == "none" and proposed == "weak":
            if not matched_interest or not any(
                evidence_grounded(term, target_text) and _term_in_vocab(term, matched_interest, {"core", "near", "adjacent"})
                for term in evidence_terms
            ):
                rejected += 1
                continue
        reason = _safe_text(raw_item.get("reason"), 160) or "模型校验后的方向相关度判定"
        decisions[unit_id] = {
            "unit_id": unit_id,
            "level": proposed,
            "level_label": LEVEL_LABELS.get(proposed, proposed),
            "matched_interest": matched_interest,
            "evidence_terms": evidence_terms,
            "reason": reason,
            "base_level": base_level,
            "source": "llm_validated",
        }

    if not decisions:
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "rejected_units": rejected,
            "decisions": {},
            "task": "positioning_direction",
        }
    validated = len(decisions)
    output = {
        **base,
        "used": True,
        "fallback_reason": None,
        "validated_units": validated,
        "rejected_units": rejected,
        "decisions": decisions,
        "task": "positioning_direction",
    }
    _cache_put(key, output)
    return output


def _term_in_core(term: str, interest: str) -> bool:
    vocab = direction_vocabulary(interest)
    key = compact_text(term)
    return bool(key) and any(compact_text(core) == key for core in vocab["core"])


def _term_in_vocab(term: str, interest: str, layers: set[str]) -> bool:
    vocab = direction_vocabulary(interest)
    key = compact_text(term)
    if not key:
        return False
    for layer in layers:
        if any(compact_text(word) == key for word in vocab.get(layer) or []):
            return True
    return False


def is_qualitative_soft_clause(text: str) -> bool:
    """判断条文是否属于可交由模型核对的定性软条款（不含明确数值/资格硬门槛）。"""

    cleaned = str(text or "").strip()
    if len(cleaned) < 6:
        return False
    if _HARD_CLAUSE_PATTERN.search(cleaned):
        return False
    if any(keyword in cleaned for keyword in ("推免资格", "应届本科毕业生", "无违纪", "学术不端", "材料", "截止")):
        return False
    return any(
        keyword in cleaned
        for keyword in ("优先", "突出", "较强", "丰富", "相关", "相近", "匹配", "加分", "参考", "鼓励", "认可", "可")
    )


def _clause_category(text: str) -> str:
    if any(keyword in text for keyword in ("科研", "论文", "专利", "学术成果", "科研项目")):
        return "research"
    if any(keyword in text for keyword in ("竞赛", "比赛", "获奖", "学科竞赛")):
        return "competition"
    if any(keyword in text for keyword in ("英语", "外语", "四级", "六级", "雅思", "托福")):
        return "english"
    if any(keyword in text for keyword in ("专业", "方向", "学科背景", "交叉")):
        return "major"
    if any(keyword in text for keyword in ("成绩", "学业", "排名", "GPA", "绩点")):
        return "academic"
    return "other"


def _profile_supports_category(category: str, summary: dict[str, Any]) -> bool:
    if not summary.get("has_profile"):
        return False
    if category == "research":
        return bool(summary.get("publications") or summary.get("research"))
    if category == "competition":
        return bool(summary.get("competitions"))
    if category == "english":
        english = summary.get("english") or {}
        return english.get("cet4") is not None or english.get("cet6") is not None
    if category == "major":
        return bool(summary.get("major") or summary.get("interests"))
    if category == "academic":
        academic = summary.get("academic") or {}
        return academic.get("gpa") is not None or academic.get("rank_percent") is not None
    return True


def _soft_messages(payload: dict[str, Any]) -> list[LLMMessage]:
    system = (
        "你是保研定位的政策软条款核对助手。只能返回一个 JSON 对象，禁止解释性前后缀、禁止 Markdown。\n"
        '返回格式：{"items":[{"clause_id":"...","policy_id":"...","article_no":null,'
        '"outcome":"matched|unknown","evidence_quote":"必须逐字出现在条款原文中的片段(>=4字)",'
        '"reason":"不超过60字的中文短句"}]}\n'
        "硬约束：1) 永远只能返回 matched 或 unknown，绝对不能返回 unmet；"
        "2) matched 必须有条款原文引用且个人证据摘要能对应；证据不足只能返回 unknown；"
        "3) 不得输出概率/百分比/分组/推荐结论；4) 不得编造条款或引用。"
    )
    user = "请逐条核对以下定性条款与个人证据摘要并返回 JSON：\n" + json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return [LLMMessage(role="system", content=system), LLMMessage(role="user", content=user)]


async def decide_policy_soft(
    *,
    clauses: list[dict[str, Any]],
    profile_summary: dict[str, Any],
    settings: Settings | None = None,
    provider: Any | None = None,
) -> dict[str, Any]:
    """调用模型核对政策定性软条款；只允许 matched/unknown，校验失败逐条回退规则 unknown。"""

    settings = settings or get_effective_settings()
    base = _base_result(settings=settings)
    if not settings.llm_configured:
        return {**base, "decisions": [], "task": "positioning_policy_soft"}
    filtered: list[dict[str, Any]] = []
    for clause in clauses or []:
        text = str(clause.get("text") or "").strip()
        if not text or not is_qualitative_soft_clause(text):
            continue
        filtered.append(
            {
                "clause_id": str(clause.get("clause_id") or ""),
                "policy_id": clause.get("policy_id"),
                "article_no": clause.get("article_no"),
                "topic": clause.get("topic") or "other",
                "text": _safe_text(text, 300),
            }
        )
    filtered = filtered[:MAX_SOFT_CLAUSES]
    if not filtered:
        return {**base, "decisions": [], "task": "positioning_policy_soft"}

    payload = {"profile": profile_summary, "clauses": filtered}
    key = _cache_key("positioning_policy_soft", settings, payload)
    cached = _cache_get(key)
    if cached is not None:
        cached["cache_hits"] = int(cached.get("cache_hits") or 0) + 1
        cached["task"] = "positioning_policy_soft"
        return cached

    timeout = float(getattr(settings, "positioning_llm_decision_timeout_seconds", 8.0) or 8.0)
    request = LLMRequest(
        messages=_soft_messages(payload),
        temperature=0.0,
        max_tokens=2048,
        response_format={"type": "json_object"},
        timeout_seconds=timeout,
        max_retries=0,
        metadata={"mode": "positioning_decision", "task": "positioning_policy_soft"},
    )
    started = _clock()
    try:
        result: LLMResult = await complete_with_fallback(request, settings=settings, provider=provider)
    except Exception as exc:  # noqa: BLE001
        logger.warning("定位政策软条款模型调用异常（%s），使用规则结果", type(exc).__name__)
        return {
            **base,
            "used": False,
            "fallback_reason": "upstream_error",
            "decisions": [],
            "task": "positioning_policy_soft",
        }
    latency_ms = max(0, int((_clock() - started) * 1000))
    base["latency_ms"] = latency_ms
    if result.degraded or not result.content.strip():
        reason = result.fallback_reason or "upstream_error"
        logger.warning("定位政策软条款模型降级（%s），使用规则结果", reason)
        return {
            **base,
            "used": False,
            "fallback_reason": reason,
            "decisions": [],
            "task": "positioning_policy_soft",
        }
    parsed = _parse_json_object(result.content)
    if not parsed or not isinstance(parsed.get("items"), list):
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "decisions": [],
            "task": "positioning_policy_soft",
        }
    if any(_has_forbidden(value, check_percent=True) for key_name, value in parsed.items() if key_name != "items"):
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "decisions": [],
            "task": "positioning_policy_soft",
        }
    by_clause_id = {item["clause_id"]: item for item in filtered if item.get("clause_id")}
    by_policy: dict[Any, list[dict[str, Any]]] = {}
    for item in filtered:
        by_policy.setdefault(item.get("policy_id"), []).append(item)

    decisions: list[dict[str, Any]] = []
    rejected = 0
    for raw_item in parsed.get("items") or []:
        if not isinstance(raw_item, dict):
            rejected += 1
            continue
        if _has_forbidden(raw_item, check_percent=True):
            rejected += 1
            continue
        clause_id = str(raw_item.get("clause_id") or "").strip()
        clause = by_clause_id.get(clause_id)
        quote = str(raw_item.get("evidence_quote") or "").strip()
        quote_norm = normalize_for_grounding(quote)
        if clause is None:
            policy_id = raw_item.get("policy_id")
            candidates = by_policy.get(policy_id) or []
            for candidate in candidates:
                if len(quote_norm) >= 4 and quote_norm in compact_text(candidate.get("text")):
                    clause = candidate
                    break
        if clause is None:
            rejected += 1
            continue
        if raw_item.get("policy_id") not in (None, clause.get("policy_id")):
            rejected += 1
            continue
        if raw_item.get("article_no") not in (None, clause.get("article_no")):
            rejected += 1
            continue
        outcome = str(raw_item.get("outcome") or "").strip().lower()
        if outcome not in {"matched", "unknown"}:
            # 包含模型违规输出的 unmet 在内，一律丢弃并退回规则 unknown
            rejected += 1
            continue
        if len(quote_norm) < 4 or quote_norm not in compact_text(clause.get("text")):
            rejected += 1
            continue
        category = _clause_category(str(clause.get("text") or ""))
        if outcome == "matched" and not _profile_supports_category(category, profile_summary):
            rejected += 1
            continue
        reason = _safe_text(raw_item.get("reason"), 160) or "模型核对后仍建议按学院原文确认"
        decisions.append(
            {
                "clause_id": clause.get("clause_id"),
                "policy_id": clause.get("policy_id"),
                "article_no": clause.get("article_no"),
                "outcome": outcome,
                "evidence_quote": quote[:200],
                "reason": reason,
                "source": "llm_validated",
            }
        )
    if not decisions:
        return {
            **base,
            "used": False,
            "fallback_reason": "invalid_output",
            "rejected_units": rejected,
            "decisions": [],
            "task": "positioning_policy_soft",
        }
    output = {
        **base,
        "used": True,
        "fallback_reason": None,
        "validated_units": len(decisions),
        "rejected_units": rejected,
        "decisions": decisions,
        "task": "positioning_policy_soft",
    }
    _cache_put(key, output)
    return output
