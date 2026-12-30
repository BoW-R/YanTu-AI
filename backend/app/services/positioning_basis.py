"""定位背景竞争力统一口径模块（纯函数，仅复用背景评估规则）。

定位不再维护第二套 GPA/论文/竞赛阈值，而是直接调用 `profile_assess_rules.assess_profile`：
- 缺项（unknown）不计 20 分、不当作弱项，按已知维度权重归一并中性标注缺口；
- 档案完整度 < 0.4 或未知维度 >= 3 或已知权重 < 0.5 时标记覆盖不足，不强行据此判匹配；
- 同时提供与背景评估同源的 strength 映射供强/弱 com 分析复用。
"""
from __future__ import annotations

from typing import Any

from app.services import profile_assess_rules
from app.services.profile_service import completeness_from_dict

DIMENSION_KEYS = ("academic", "research", "competition", "english", "major_fit")
DIMENSION_LABELS: dict[str, str] = {
    "academic": "学业竞争力",
    "research": "科研竞争力",
    "competition": "竞赛竞争力",
    "english": "英语能力",
    "major_fit": "专业匹配",
}
LEGACY_BACKGROUND_LABELS: dict[str, str] = {
    "strong": "背景竞争力较强",
    "good": "背景竞争力中上",
    "medium": "背景竞争力中等",
    "weak": "背景竞争力偏基础",
    "unknown": "背景竞争力待补充",
}


def legacy_background_level_label(band: str) -> str:
    """把新档位映射为既有 `background_level` 字段文案风格（保留旧字段名与风格）。"""

    return LEGACY_BACKGROUND_LABELS.get(str(band or "unknown"), LEGACY_BACKGROUND_LABELS["unknown"])


def strength_from_band(band: str) -> str:
    """把五维 band 映射为既有 strong/medium/weak/unknown 强度枚举。"""

    mapping = {"strong": "strong", "good": "medium", "medium": "medium", "weak": "weak", "unknown": "unknown"}
    return mapping.get(str(band or "unknown"), "unknown")


def _empty_dimensions() -> dict[str, dict[str, Any]]:
    dimensions: dict[str, dict[str, Any]] = {}
    for key in DIMENSION_KEYS:
        dim = profile_assess_rules.unknown_dimension(
            "尚未填写个人档案，暂无法评估。",
            weight=profile_assess_rules.WEIGHTS.get(key),
        )
        dimensions[key] = _dimension_payload(dim, key)
    return dimensions


def _dimension_payload(dim: dict[str, Any], key: str) -> dict[str, Any]:
    return {
        "score": int(dim.get("score") or 0),
        "band": str(dim.get("band") or "unknown"),
        "level": str(dim.get("level") or "unknown"),
        "level_label": str(dim.get("level_label") or "待补充"),
        "weight": float(profile_assess_rules.WEIGHTS.get(key, 0.0)),
        "evidence": [str(item) for item in (dim.get("evidence") or [])],
        "summary": str(dim.get("summary") or ""),
    }


def build_background_competence(
    profile: dict[str, Any] | None,
    *,
    completeness: float | None = None,
) -> dict[str, Any]:
    """按背景评估同一规则计算定位背景竞争力、缺项与覆盖度。"""

    if completeness is None:
        completeness, _missing = completeness_from_dict(profile)
    completeness = float(completeness or 0.0)

    if not profile:
        dimensions = _empty_dimensions()
        raw_assessment: dict[str, dict[str, Any]] = {}
    else:
        raw_assessment = profile_assess_rules.assess_profile(profile, completeness)
        dimensions = {key: _dimension_payload(raw_assessment[key], key) for key in DIMENSION_KEYS}

    known_keys = [key for key in DIMENSION_KEYS if dimensions[key]["level"] != "unknown"]
    unknown_dimensions = [key for key in DIMENSION_KEYS if dimensions[key]["level"] == "unknown"]
    known_weight = round(sum(profile_assess_rules.WEIGHTS[key] for key in known_keys), 4)
    score: int | None
    if known_keys and known_weight >= 0.5:
        score = int(
            round(
                sum(profile_assess_rules.WEIGHTS[key] * dimensions[key]["score"] for key in known_keys)
                / known_weight
            )
        )
    else:
        score = None

    insufficient = score is None or completeness < 0.4 or len(unknown_dimensions) >= 3
    band = "unknown" if insufficient else profile_assess_rules.band_for_score(score or 0)
    level_label = profile_assess_rules.LEVEL_LABELS.get(band, "待补充")
    return {
        "basis": "profile_assess_rules",
        "rubric_version": profile_assess_rules.RUBRIC_VERSION,
        "dimensions": dimensions,
        "score": score,
        "band": band,
        "level_label": level_label,
        "evidence_coverage": "insufficient" if insufficient else "sufficient",
        "known_weight": known_weight,
        "unknown_dimensions": unknown_dimensions,
        "completeness": round(completeness, 4),
        "effective_score": score,
        "com_adjustment": 0,
    }


def dimension_labels(competence: dict[str, Any]) -> dict[str, str]:
    """返回五维中文档位标签映射。"""

    return {
        key: str((competence.get("dimensions") or {}).get(key, {}).get("level_label") or "待补充")
        for key in DIMENSION_KEYS
    }


def major_fit_band(competence: dict[str, Any]) -> str:
    """取专业匹配维度的 band 作为方向合成的个人匹配轴。"""

    return str((competence.get("dimensions") or {}).get("major_fit", {}).get("band") or "unknown")


def major_fit_evidence(competence: dict[str, Any]) -> list[str]:
    return list((competence.get("dimensions") or {}).get("major_fit", {}).get("evidence") or [])


def com_strengths(competence: dict[str, Any]) -> dict[str, str]:
    """构造强/弱 com 分析所需学业/科研强度映射（与五维规则完全同源）。"""

    dims = competence.get("dimensions") or {}
    return {
        "academic": strength_from_band(str((dims.get("academic") or {}).get("band") or "unknown")),
        "research": strength_from_band(str((dims.get("research") or {}).get("band") or "unknown")),
    }


def build_profile_factors(
    profile: dict[str, Any] | None,
    competence: dict[str, Any],
    *,
    interests: list[str] | None = None,
) -> dict[str, Any]:
    """基于五维证据生成个人优势/中性缺口与旧 `background_level` 字段。"""

    advantages: list[str] = []
    gaps: list[str] = []
    dims = competence.get("dimensions") or {}
    if not profile:
        advantages.append("尚未填写个人档案，暂无法列出个人优势。")
        gaps.append("尚未填写个人背景档案，无法评估申请差距")
    else:
        for key in DIMENSION_KEYS:
            dim = dims.get(key) or {}
            label = DIMENSION_LABELS[key]
            band = str(dim.get("band") or "unknown")
            evidence = [str(item) for item in (dim.get("evidence") or []) if str(item).strip()]
            summary = str(dim.get("summary") or "").strip()
            if band == "strong":
                detail = evidence[0] if evidence else summary
                advantages.append(f"{label}强：{detail}" if detail else f"{label}强")
            elif band == "good":
                detail = evidence[0] if evidence else summary
                advantages.append(f"{label}较高：{detail}" if detail else f"{label}较高")
            elif band == "unknown":
                gaps.append(f"{label}信息未填写，暂无法判断（不计为弱项）")
            elif band == "weak":
                detail = evidence[0] if evidence else summary
                gaps.append(f"{label}待核对：{detail}" if detail else f"{label}待核对")
        if interests:
            advantages.append("目标研究方向明确：" + "、".join(str(x) for x in interests[:4]))
        if competence.get("evidence_coverage") == "insufficient":
            gaps.append("背景信息覆盖不足，暂按方向与院校层次保守核对；补充关键字段可提高判断精度")
        if not advantages:
            advantages.append("已建立个人背景档案，可在此基础上继续补充与验证各项条件。")
        if not gaps:
            gaps.append("公开申请条件中的具体条款仍需按目标院校当年通知逐项核对")
    return {
        "advantages": advantages,
        "gaps": gaps,
        "background_level": legacy_background_level_label(str(competence.get("band") or "unknown")),
        "background_competence": competence,
    }
