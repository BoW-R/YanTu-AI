"""学院强弱 com 归一与用户优势类型匹配服务。

数据来源：
- `universities.json` 学院显式字段（com_type/com_raw/com_basis/com_source/com_source_url/com_verified_at）；
- `reviews/review_entries.json` 中 `entry_kind=department_com` 的经验性院校评价线索（保留原文，不冒充官方条款）。

规则：无可靠依据一律返回 unknown，不猜测；人工/官方字段优先于经验评价；冲突归并 mixed；
用户优势类型仅基于已填写档案字段，缺失记 unknown；com 仅作定性辅助，不输出录取概率。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from app.services import profile_assess_rules
from app.services.runtime_config_service import get_effective_settings as get_settings

VALID_COM_TYPES = {"strong", "weak", "mixed", "unknown"}
VALID_COM_SOURCES = {"department_review", "official_policy", "manual"}
COM_SOURCE_PRIORITY = {"manual": 3, "official_policy": 2, "department_review": 1}
COM_TYPE_LABELS = {"strong": "强com", "weak": "弱com", "mixed": "混合com", "unknown": "未标注"}
COM_FIT_LABELS = {"high": "匹配", "medium": "一般", "low": "偏低", "unknown": "待核对"}
ADVANTAGE_LABELS = {
    "academic": "学业优势（绩点/排名）",
    "research": "科研优势（科研/论文/竞赛）",
    "balanced": "学业与科研均衡",
    "low": "暂无明显优势项",
    "unknown": "优势待补充",
}

_COM_CACHE_LOCK = threading.Lock()
_COM_CACHE: dict[tuple[str, int], list[dict[str, Any]]] = {}


def _normalize(value: Any) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"[\s·\-_（）()]", "", text)


def _name_variants(value: Any) -> set[str]:
    text = str(value or "").strip()
    if not text:
        return set()
    parts = re.split(r"[、，,;；/]+", text)
    parts.extend(re.findall(r"[（(]([^（）()]+)[)）]", text))
    parts.append(re.sub(r"[（(][^（）()]*[)）]", "", text))
    variants = {_normalize(part) for part in parts if _normalize(part)}
    full = _normalize(text)
    if full:
        variants.add(full)
    return variants


def _college_matches(left: Any, right: Any) -> bool:
    left_variants = _name_variants(left)
    return bool(left_variants and left_variants & _name_variants(right))


def normalize_com_value(raw: Any) -> dict[str, Any]:
    """把原始强弱 com 文本归一为 strong/weak/mixed/unknown，并保留原文与说明。"""

    text = str(raw or "").strip()
    if not text:
        return {"com_type": "unknown", "com_raw": None, "note": "未提供强弱 com 线索"}
    if "://" in text or text.lower().startswith(("http", "www.")):
        return {"com_type": "unknown", "com_raw": text[:200], "note": "原始值疑似链接，无法识别为强弱 com"}
    has_strong = "强" in text
    has_weak = "弱" in text
    if has_strong and has_weak:
        return {"com_type": "mixed", "com_raw": text[:200], "note": "原文同时包含强/弱 com，需按学历层次或学院细分核对"}
    if has_strong:
        return {"com_type": "strong", "com_raw": text[:200], "note": "强 com：更看重学院统一考核与学业综合排序"}
    if has_weak:
        return {"com_type": "weak", "com_raw": text[:200], "note": "弱 com：导师/科研背景发挥空间相对更大"}
    return {"com_type": "unknown", "com_raw": text[:200], "note": "无法识别为强/弱 com"}


def _review_entries_path() -> Path:
    directory = Path(getattr(get_settings(), "knowledge_dir", "./data/knowledge"))
    return directory / "reviews" / "review_entries.json"


def load_department_com_records(knowledge_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """读取并缓存 `department_com` 经验性院校评价，按 normalized 学校+学院聚合所需字段。"""

    path = Path(knowledge_dir) / "reviews" / "review_entries.json" if knowledge_dir else _review_entries_path()
    try:
        stat = path.stat()
    except OSError:
        return []
    cache_key = (str(path.resolve()), stat.st_mtime_ns)
    with _COM_CACHE_LOCK:
        cached = _COM_CACHE.get(cache_key)
        if cached is not None:
            return cached
    records: list[dict[str, Any]] = []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = raw.get("items") if isinstance(raw, dict) else raw
    for item in items or []:
        if not isinstance(item, dict) or item.get("entry_kind") != "department_com":
            continue
        payload = item.get("review_payload") if isinstance(item.get("review_payload"), dict) else {}
        raw_com = payload.get("强弱com")
        normalized = normalize_com_value(raw_com)
        records.append(
            {
                "id": item.get("builtin_key") or item.get("id"),
                "school": str(item.get("school") or "").strip(),
                "college": str(item.get("college") or "").strip(),
                "com_type": normalized["com_type"],
                "com_raw": normalized["com_raw"],
                "note": normalized["note"],
                "evidence": str(item.get("note") or "")[:240] or None,
                "source_name": str(item.get("source_name") or "用户提供附件整理")[:120],
                "updated_date": item.get("updated_date") or None,
                "credibility": item.get("credibility") or "pending_verification",
            }
        )
    with _COM_CACHE_LOCK:
        _COM_CACHE.clear()
        _COM_CACHE[cache_key] = records
    return records


def _school_matches(left: Any, right: Any) -> bool:
    left_norm = _normalize(left)
    right_norm = _normalize(right)
    if not left_norm or not right_norm:
        return False
    return left_norm == right_norm or left_norm in right_norm or right_norm in left_norm


def _aggregate_review_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """合并同校同学院多条评价线索：一致取该值，出现强/弱冲突或 mixed 归 mixed，其余未知。"""

    if not records:
        return {}
    known = [record for record in records if record.get("com_type") in {"strong", "weak", "mixed"}]
    types = {record["com_type"] for record in known}
    if not known:
        final_type = "unknown"
    elif types == {"strong"}:
        final_type = "strong"
    elif types == {"weak"}:
        final_type = "weak"
    elif "mixed" in types or types == {"strong", "weak"}:
        final_type = "mixed"
    else:
        final_type = "unknown"
    raws = list(dict.fromkeys([record.get("com_raw") for record in records if record.get("com_raw")]))[:4]
    dates = sorted({str(record.get("updated_date")) for record in records if record.get("updated_date")})
    evidence_notes = [record.get("evidence") for record in records if record.get("evidence")][:3]
    basis_parts = [f"院校评价线索：{' / '.join(raws)}" if raws else "院校评价线索未标注强弱 com"]
    if final_type == "mixed" and len(types) > 1:
        basis_parts.append("多条线索存在强/弱差异，已保守归为混合，请按学院官方政策核对")
    if evidence_notes:
        basis_parts.append("经验说明：" + "；".join(evidence_notes))
    return {
        "com_type": final_type,
        "com_raw": " / ".join(raws) if raws else None,
        "com_source": "department_review",
        "com_source_level": "review",
        "com_basis": "；".join(basis_parts)[:600],
        "com_source_url": None,
        "com_verified_at": dates[-1] if dates else None,
        "com_evidence": [
            {
                "id": record.get("id"),
                "com_type": record.get("com_type"),
                "com_raw": record.get("com_raw"),
                "note": record.get("evidence"),
                "updated_date": record.get("updated_date"),
            }
            for record in records[:6]
        ],
    }


def _explicit_com(payload: dict[str, Any], level: str) -> dict[str, Any] | None:
    com_type = str(payload.get("com_type") or "").strip().lower()
    if not com_type or com_type not in VALID_COM_TYPES or com_type == "unknown":
        return None
    source = str(payload.get("com_source") or "").strip().lower()
    if source not in VALID_COM_SOURCES:
        source = "manual" if level == "college" else "official_policy"
    return {
        "com_type": com_type,
        "com_raw": payload.get("com_raw") or payload.get("com_basis") or None,
        "com_source": source,
        "com_source_level": level,
        "com_basis": payload.get("com_basis") or None,
        "com_source_url": payload.get("com_source_url") or None,
        "com_verified_at": payload.get("com_verified_at") or None,
        "com_evidence": [],
    }


def resolve_college_com(
    school: str,
    college: str | None,
    university_data: dict[str, Any] | None = None,
    *,
    com_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """解析指定「学校+学院」的强弱 com：显式字段优先，其次聚合既有院校评价线索，无依据保持 unknown。"""

    data = university_data or {}
    explicit: list[dict[str, Any]] = []
    if college:
        for entry in data.get("colleges") or []:
            if isinstance(entry, dict) and _college_matches(entry.get("college"), college):
                resolved = _explicit_com(entry, "college")
                if resolved:
                    explicit.append(resolved)
    if explicit:
        explicit.sort(key=lambda item: COM_SOURCE_PRIORITY.get(item["com_source"], 0), reverse=True)
        return {**explicit[0], "college": college}

    records = com_records if com_records is not None else load_department_com_records()
    matched = [
        record
        for record in records
        if _school_matches(record.get("school"), school) and college and _college_matches(record.get("college"), college)
    ]
    if matched:
        aggregated = _aggregate_review_records(matched)
        aggregated["college"] = college
        return aggregated

    school_default = _explicit_com(data, "school")
    if school_default and not college:
        return school_default
    if school_default:
        school_default = {
            **school_default,
            "com_source_level": "school",
            "com_basis": (school_default.get("com_basis") or "") + "（学校级默认，学院级未单独标注，请核对学院政策）",
        }
        return {**school_default, "college": college}

    return {
        "com_type": "unknown",
        "com_raw": None,
        "com_source": None,
        "com_source_level": None,
        "com_basis": "暂未收录该学院的强/弱 com 线索",
        "com_source_url": None,
        "com_verified_at": None,
        "com_evidence": [],
        "college": college,
    }


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


_BAND_TO_STRENGTH = {
    "strong": "strong",
    "good": "medium",
    "medium": "medium",
    "weak": "weak",
    "unknown": "unknown",
}


def academic_strength(profile: dict[str, Any] | None) -> str:
    """复用背景评估 `assess_academic` 口径（GPA/排名分档，3.9/4.0 强、3.7/4.0 仅 medium）。"""

    if not profile:
        return "unknown"
    dimension = profile_assess_rules.assess_academic(profile)
    return _BAND_TO_STRENGTH.get(str(dimension.get("band") or "unknown"), "unknown")


def research_strength(profile: dict[str, Any] | None) -> str:
    """复用背景评估 `assess_research` 口径（按期刊分区/会议级别与作者/状态，不按条数）。"""

    if not profile:
        return "unknown"
    dimension = profile_assess_rules.assess_research(profile)
    return _BAND_TO_STRENGTH.get(str(dimension.get("band") or "unknown"), "unknown")


def advantage_type(profile: dict[str, Any] | None) -> str:
    """结合学业与科研强度给出 academic / research / balanced / low / unknown 优势类型。"""

    academic = academic_strength(profile)
    research = research_strength(profile)
    if academic == "unknown" and research == "unknown":
        return "unknown"
    if academic == "strong" and research == "strong":
        return "balanced"
    if research == "strong":
        return "research"
    if academic == "strong":
        return "academic"
    if academic == "medium" and research in {"weak", "unknown"}:
        return "academic"
    if research == "medium" and academic in {"weak", "unknown"}:
        return "research"
    return "low"


def com_fit_for(
    com_type: str,
    advantage: str,
    strengths: dict[str, str] | None = None,
) -> str:
    """按强弱 com 匹配表返回 high/medium/low/unknown 定性匹配度。

    `strengths` 传入时按同源强度细化：强 com 仅在学业 strong 时 high、学业仅 medium 时 medium；
    弱 com 仅在科研 strong 时 high、科研仅 medium 时 medium。不传时保持旧矩阵兼容。
    """

    if com_type not in {"strong", "weak", "mixed"}:
        return "unknown"
    if advantage in {"unknown", "low"}:
        return "unknown"
    if com_type == "mixed":
        return "medium"
    if com_type == "strong":
        if advantage not in {"academic", "balanced"}:
            return "low"
        if strengths is None:
            return "high"
        strength = str(strengths.get("academic") or "unknown")
        if strength == "strong":
            return "high"
        if strength == "medium":
            return "medium"
        return "low"
    if com_type == "weak":
        if advantage not in {"research", "balanced"}:
            return "low"
        if strengths is None:
            return "high"
        strength = str(strengths.get("research") or "unknown")
        if strength == "strong":
            return "high"
        if strength == "medium":
            return "medium"
        return "low"
    return "unknown"


def com_adjustment_for(com_fit: str, advantage: str) -> int:
    """有界定性调整：仅影响背景梯度边界，不覆盖政策硬性条件，不构成录取概率。"""

    if com_fit == "high" and advantage in {"academic", "research", "balanced"}:
        return 4
    if com_fit == "medium":
        return 2
    if com_fit == "low" and advantage in {"academic", "research", "balanced"}:
        return -2
    return 0


def analyze_com_match(
    com: dict[str, Any],
    profile: dict[str, Any] | None,
    *,
    strengths: dict[str, str] | None = None,
) -> dict[str, Any]:
    """组合学院 com 与用户优势画像，输出响应所需 com_analysis 字段。

    `strengths` 可由定位层传入已按五维规则预计算的结果，避免同一档案重复计算口径漂移。
    """

    academic = str((strengths or {}).get("academic") or academic_strength(profile))
    research = str((strengths or {}).get("research") or research_strength(profile))
    combined = {"academic": academic, "research": research}
    if academic == "unknown" and research == "unknown":
        advantage = "unknown"
    elif academic == "strong" and research == "strong":
        advantage = "balanced"
    elif research == "strong":
        advantage = "research"
    elif academic == "strong":
        advantage = "academic"
    elif academic == "medium" and research in {"weak", "unknown"}:
        advantage = "academic"
    elif research == "medium" and academic in {"weak", "unknown"}:
        advantage = "research"
    else:
        advantage = "low"
    com_type = str(com.get("com_type") or "unknown")
    com_fit = com_fit_for(com_type, advantage, strengths=combined)
    adjustment = com_adjustment_for(com_fit, advantage)
    com_label = COM_TYPE_LABELS.get(com_type, "未标注")
    fit_label = COM_FIT_LABELS.get(com_fit, "待核对")
    advantage_label = ADVANTAGE_LABELS.get(advantage, "优势待补充")
    if com_type == "unknown":
        note = "暂未收录该学院强弱 com 线索，未按 com 类型调整分组。"
    elif advantage in {"unknown", "low"}:
        note = f"该学院为{com_label}；个人优势项尚不明确，暂不按优势类型调整。"
    elif com_fit == "high":
        note = f"该学院为{com_label}，与你当前的{advantage_label}匹配度较高，分组梯度仅作有界定性参考。"
    elif com_fit == "low":
        note = f"该学院为{com_label}，与当前{advantage_label}匹配度偏低，仅作梯度参考，仍需核对学院官方政策。"
    else:
        note = f"该学院为{com_label}，需结合学历层次与学院官方政策进一步核对。"
    return {
        "college": com.get("college"),
        "com_type": com_type,
        "com_type_label": com_label,
        "com_raw": com.get("com_raw"),
        "com_source": com.get("com_source"),
        "com_source_level": com.get("com_source_level"),
        "com_basis": re.sub(r"[，,；;]?\s*请以[^。；\n]{0,30}(?:为准|为参考)[。；;]?", "", str(com.get("com_basis") or "")).strip() or None,
        "com_source_url": com.get("com_source_url"),
        "com_verified_at": com.get("com_verified_at"),
        "com_evidence": com.get("com_evidence") or [],
        "user_advantage_type": advantage,
        "user_advantage_label": advantage_label,
        "user_academic_strength": academic,
        "user_research_strength": research,
        "com_fit": com_fit,
        "com_fit_label": fit_label,
        "com_adjustment": adjustment,
        "note": re.sub(r"（[^）]*以学院官方政策为准[^）]*）", "", note) + "（强/弱 com 属经验性参考，请结合学院官方政策核对）",
    }
