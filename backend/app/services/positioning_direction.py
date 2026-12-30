"""定位方向相关度分级纯规则模块（不访问网络/数据库/模型）。

把方向匹配从扁平别名子串命中升级为可解释的四级相关度：
- strong（强相关）：兴趣方向的 core 核心词直接命中目标文本；
- medium（中等相关）：无 core 命中，但 near 邻近词命中学院研究方向/导师方向；
- weak（弱相关）：仅 adjacent 相邻学科词命中，或仅在学院名/专业名大类吻合；
- none（无关）：未命中任何词；公开方向信息缺失时额外标记 target_info_missing，不推断为无关。

同时复用 `profile_assess_rules.assess_major_fit` 的本科专业与科研经历匹配结果，
按 target × user 合成表给出最终相关度，避免“相近专业宽泛命中”被包装成强相关。
"""
from __future__ import annotations

import re
from typing import Any

LEVEL_ORDER: dict[str, int] = {"strong": 3, "medium": 2, "weak": 1, "none": 0}
VALID_LEVELS = ("strong", "medium", "weak", "none")
LEVEL_LABELS: dict[str, str] = {
    "strong": "强相关",
    "medium": "中等相关",
    "weak": "弱相关",
    "none": "无关",
}
FIT_LEVEL_FOR_DIRECTION: dict[str, str] = {
    "strong": "high",
    "medium": "medium",
    "weak": "low",
    "none": "none",
}
SOURCE_LABELS: dict[str, str] = {
    "college": "学院名称",
    "college_major": "学院专业设置",
    "college_area": "学院公开研究方向",
    "mentor_area": "导师公开研究方向",
}
RESEARCH_SOURCES = {"college_area", "mentor_area"}

# 规范方向词表：core 强目标证据 / near 中等目标证据 / adjacent 仅相邻学科弱证据。
DIRECTION_TAXONOMY: dict[str, dict[str, list[str]]] = {
    "人工智能": {
        "aliases": ["人工智能", "智能科学与技术", "智能科学", "AI", "CV"],
        "core": [
            "人工智能", "机器学习", "深度学习", "计算机视觉", "自然语言处理", "模式识别",
            "强化学习", "数据挖掘", "大模型", "大语言模型", "智能体", "多模态", "AI", "CV",
        ],
        "near": [
            "具身智能", "机器人学习", "智能控制", "智能感知", "自动驾驶", "智能驾驶", "智能系统",
            "神经符号学习", "图像处理", "信息融合", "目标识别",
        ],
        "adjacent": [
            "计算机科学与技术", "软件工程", "电子信息", "通信工程", "信息与通信工程",
            "自动化", "控制科学与工程", "控制理论", "信号处理", "信息安全", "网络空间安全",
        ],
    },
    "具身智能": {
        "aliases": ["具身智能", "embodied"],
        "core": ["具身智能", "机器人学习", "智能机器人", "机器人", "机械臂", "embodied", "robot"],
        "near": ["人工智能", "机器学习", "强化学习", "智能控制", "自动驾驶", "多模态"],
        "adjacent": ["自动化", "控制科学与工程", "机械工程", "电子信息"],
    },
    "机器学习": {
        "aliases": ["机器学习"],
        "core": [
            "机器学习", "深度学习", "人工智能", "计算机视觉", "自然语言处理", "数据挖掘",
            "强化学习", "模式识别", "大模型", "大语言模型", "多模态",
        ],
        "near": ["具身智能", "机器人学习", "智能科学", "智能感知", "自动驾驶", "数据科学", "大数据"],
        "adjacent": [
            "计算机科学与技术", "软件工程", "电子信息", "通信工程", "自动化",
            "控制科学与工程", "信号处理", "数学", "统计学",
        ],
    },
    "自动化": {
        "aliases": ["自动化", "控制", "控制科学与工程", "控制工程", "自动控制"],
        "core": [
            "自动化", "控制科学与工程", "控制理论", "控制算法", "智能控制", "模式识别",
            "导航", "制导", "检测技术与自动化装置", "控制科学与工程",
        ],
        "near": ["机器人", "人工智能", "机器学习", "电子信息", "信号处理", "机器视觉"],
        "adjacent": ["计算机科学与技术", "机械工程", "电气工程", "通信工程"],
    },
    "电子信息": {
        "aliases": ["电子信息", "通信工程", "信息与通信工程", "通信", "电子科学与技术"],
        "core": [
            "电子信息", "信息与通信工程", "通信工程", "信号与信息处理", "电路与系统",
            "集成电路", "光电信息", "电子科学与技术", "微电子",
        ],
        "near": ["信号处理", "图像处理", "人工智能", "机器学习", "自动化", "控制科学与工程"],
        "adjacent": ["计算机科学与技术", "软件工程", "网络空间安全", "电气工程"],
    },
    "轨道交通": {
        "aliases": ["轨道交通", "轨道交通信号与控制", "铁路信号", "铁道信号", "轨道信号与控制"],
        "core": [
            "轨道交通", "铁道信号", "铁路信号", "列车运行控制", "列控", "高速铁路",
            "轨道信号与控制", "轨道交通信号与控制",
        ],
        "near": ["控制科学与工程", "自动化", "智能控制", "交通工程", "交通运输"],
        "adjacent": ["电子信息", "通信工程", "机械工程"],
    },
    "计算机": {
        "aliases": ["计算机", "计算机科学与技术"],
        "core": [
            "计算机科学与技术", "计算机", "计算机系统", "系统结构", "算法", "软件工程",
            "网络空间安全", "数据科学", "大数据", "人工智能", "机器学习",
        ],
        "near": ["软件", "信息安全", "电子信息", "自动化", "控制科学与工程"],
        "adjacent": ["通信工程", "数学", "统计学", "机械工程"],
    },
    "软件工程": {
        "aliases": ["软件工程"],
        "core": ["软件工程", "软件", "软件测试", "软件体系结构", "程序分析", "系统软件"],
        "near": ["计算机科学与技术", "人工智能", "数据科学", "网络空间安全", "大数据"],
        "adjacent": ["电子信息", "自动化", "通信工程"],
    },
    "网络空间安全": {
        "aliases": ["网络空间安全", "网络安全", "信息安全"],
        "core": ["网络空间安全", "网络安全", "信息安全", "密码", "系统安全", "数据安全"],
        "near": ["计算机科学与技术", "软件工程", "人工智能", "数据科学"],
        "adjacent": ["电子信息", "通信工程", "数学"],
    },
    "数据科学": {
        "aliases": ["数据科学", "数据科学和大数据技术", "大数据"],
        "core": ["数据科学", "大数据", "数据挖掘", "数据分析", "统计学"],
        "near": ["人工智能", "机器学习", "计算机视觉", "自然语言处理", "强化学习"],
        "adjacent": ["计算机科学与技术", "软件工程", "数学", "电子信息"],
    },
    "数学": {
        "aliases": ["数学", "数学与应用数学", "应用数学", "统计学", "统计"],
        "core": [
            "数学与应用数学", "应用数学", "统计学", "概率论", "数值分析", "优化理论",
            "随机过程", "计算数学", "数学",
        ],
        "near": ["人工智能", "机器学习", "数据挖掘", "数据科学"],
        "adjacent": ["计算机科学与技术", "电子信息", "自动化"],
    },
    "机械工程": {
        "aliases": ["机械工程", "机械", "机械设计制造及其自动化", "智能制造", "机电"],
        "core": ["机械工程", "机械设计制造及其自动化", "智能制造", "机电", "车辆工程", "机械"],
        "near": ["机器人工程", "机器人", "具身智能", "控制科学与工程", "自动化"],
        "adjacent": ["电子信息", "材料科学与工程"],
    },
}

_COMPACT_PATTERN = re.compile(r"[\s·•\-_/\\,，、;；:：()（）\[\]【】{}<>《》\"'“”‘’!！?？。.]+")
_ASCII_TERM = re.compile(r"^[a-z0-9 ]+$")
_CJK_PATTERN = re.compile(r"[一-鿿]")


def _to_halfwidth(value: Any) -> str:
    chars: list[str] = []
    for char in str(value or ""):
        code = ord(char)
        if code == 0x3000:
            chars.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(char)
    return "".join(chars)


def normalize_text(value: Any) -> str:
    """小写、全角转半角并压缩空白，用于英文边界与展示匹配。"""

    text = _to_halfwidth(value).lower()
    return re.sub(r"\s+", " ", text).strip()


def compact_text(value: Any) -> str:
    """归一化后去除空白与标点，用于中文词条子串定位。"""

    return _COMPACT_PATTERN.sub("", normalize_text(value))


def normalize_for_grounding(value: Any) -> str:
    """模型证据词 grounding 校验用的统一归一化形式。"""

    return compact_text(value)


def _alias_entries() -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for canonical, data in DIRECTION_TAXONOMY.items():
        names = [canonical, *(data.get("aliases") or [])]
        for name in names:
            key = compact_text(name)
            if key:
                entries.append((key, canonical))
    # 长词优先，避免“控制”抢先匹配“轨道交通信号与控制”
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


_ALIAS_ENTRIES = _alias_entries()


def resolve_canonical_interest(interest: str) -> str:
    """把用户填写方向映射到规范方向；未收录时返回归一化后的原方向名。"""

    key = compact_text(interest)
    if not key:
        return ""
    for alias, canonical in _ALIAS_ENTRIES:
        if key == alias:
            return canonical
    for alias, canonical in _ALIAS_ENTRIES:
        if alias and (alias in key or key in alias):
            return canonical
    return str(interest or "").strip()


def _fallback_terms(interest: str) -> dict[str, list[str]]:
    """词表未覆盖的方向：以原词为核心，并补充规则模块中同域关键词作为邻近词。"""

    try:
        from app.services import profile_assess_rules

        _, keywords = profile_assess_rules._classify_interests([interest])
    except Exception:  # noqa: BLE001
        keywords = []
    core = [str(interest).strip()] if str(interest).strip() else []
    near = [word for word in keywords if word not in {compact_text(item) for item in core}]
    return {"core": core, "near": near[:8], "adjacent": []}


def direction_vocabulary(interest: str) -> dict[str, Any]:
    """返回一个兴趣方向的规范名与 core/near/adjacent 三层词表。"""

    canonical = resolve_canonical_interest(interest)
    data = DIRECTION_TAXONOMY.get(canonical)
    if data:
        return {
            "interest": str(interest or "").strip(),
            "canonical": canonical,
            "core": list(data.get("core") or []),
            "near": list(data.get("near") or []),
            "adjacent": list(data.get("adjacent") or []),
        }
    terms = _fallback_terms(interest)
    return {
        "interest": str(interest or "").strip(),
        "canonical": canonical,
        "core": terms["core"],
        "near": terms["near"],
        "adjacent": terms["adjacent"],
    }


def _term_matches(term: str, text: str, compact: str) -> bool:
    raw = str(term or "").strip()
    if not raw:
        return False
    if _ASCII_TERM.match(raw.lower()):
        pattern = rf"(?<![a-z0-9]){re.escape(raw.lower())}(?![a-z0-9])"
        return re.search(pattern, text) is not None
    key = compact_text(raw)
    if len(key) < 2:
        return False
    return key in compact


def _target_snippets(unit_fields: dict[str, Any] | None) -> list[tuple[str, str]]:
    fields = unit_fields or {}
    snippets: list[tuple[str, str]] = []
    college_name = str(fields.get("college_name") or "").strip()
    if college_name:
        snippets.append(("college", college_name))
    for major in fields.get("majors") or []:
        if str(major or "").strip():
            snippets.append(("college_major", str(major)))
    for area in fields.get("research_areas") or []:
        if str(area or "").strip():
            snippets.append(("college_area", str(area)))
    for area in fields.get("mentor_areas") or []:
        if str(area or "").strip():
            snippets.append(("mentor_area", str(area)))
    return snippets


def evaluate_target_direction(interest: str, unit_fields: dict[str, Any] | None) -> dict[str, Any]:
    """评估一个兴趣方向与单个定位单元目标文本的相关度（target 轴）。"""

    snippets = _target_snippets(unit_fields)
    has_details = any(source in {"college_major", "college_area", "mentor_area"} for source, _ in snippets)
    if not str(interest or "").strip():
        return {
            "target_level": "none",
            "evidence_terms": [],
            "evidence_sources": [],
            "target_info_missing": False,
            "has_details": has_details,
        }
    vocab = direction_vocabulary(interest)
    prepared = [(source, normalize_text(text), compact_text(text)) for source, text in snippets]
    tiers: list[tuple[str, str, str, str]] = []  # (level, term, source, raw)
    for tier, terms in (("strong", vocab["core"]), ("medium", vocab["near"]), ("weak", vocab["adjacent"])):
        for term in terms:
            for source, _text, compact in prepared:
                if _term_matches(term, _text, compact):
                    tiers.append((tier, str(term), source, str(term)))
    if tiers:
        # 核心词在任意字段命中即强相关
        core_hits = [item for item in tiers if item[0] == "strong"]
        if core_hits:
            terms = list(dict.fromkeys(item[1] for item in core_hits))
            sources = list(dict.fromkeys(item[2] for item in core_hits))
            return {
                "target_level": "strong",
                "evidence_terms": terms[:8],
                "evidence_sources": sources,
                "target_info_missing": False,
                "has_details": has_details,
            }
        # 邻近词仅在研究方向/导师方向命中才记中等；仅在学院名/专业名命中降为弱相关
        near_hits = [item for item in tiers if item[0] == "medium"]
        if near_hits and any(item[2] in RESEARCH_SOURCES for item in near_hits):
            strong_near = [item for item in near_hits if item[2] in RESEARCH_SOURCES]
            terms = list(dict.fromkeys(item[1] for item in strong_near))
            sources = list(dict.fromkeys(item[2] for item in strong_near))
            return {
                "target_level": "medium",
                "evidence_terms": terms[:8],
                "evidence_sources": sources,
                "target_info_missing": False,
                "has_details": has_details,
            }
        # 其余邻近命中（仅学院名/专业名）或相邻学科命中均为弱相关
        weak_hits = near_hits + [item for item in tiers if item[0] == "weak"]
        terms = list(dict.fromkeys(item[1] for item in weak_hits))
        sources = list(dict.fromkeys(item[2] for item in weak_hits))
        return {
            "target_level": "weak",
            "evidence_terms": terms[:8],
            "evidence_sources": sources,
            "target_info_missing": False,
            "has_details": has_details,
        }
    target_info_missing = not has_details
    return {
        "target_level": "none",
        "evidence_terms": [],
        "evidence_sources": [],
        "target_info_missing": target_info_missing,
        "has_details": has_details,
    }


def combine_direction_level(
    target_level: str,
    user_alignment: str,
    *,
    target_info_missing: bool = False,
) -> tuple[str, bool]:
    """按 target × user 合成表返回最终方向相关度与是否缺少个人匹配信息。"""

    target = target_level if target_level in LEVEL_ORDER else "none"
    user = str(user_alignment or "unknown")
    user_missing = user == "unknown"
    if target == "none":
        return "none", user_missing
    if target == "weak":
        return "weak", user_missing
    if target == "medium":
        return "medium", user_missing
    # target == strong
    if user in {"strong", "good"}:
        return "strong", False
    if user in {"medium", "unknown"}:
        return "medium", user_missing
    return "weak", False


def _reason_text(
    *,
    target_level: str,
    final_level: str,
    target_info_missing: bool,
    user_alignment: str,
    user_alignment_missing: bool,
    matched_interest: str,
) -> str:
    if target_info_missing:
        return "公开信息暂未收录该学院研究方向，无法判断是否匹配（建议打开官网核对）"
    if target_level == "strong":
        base = "目标方向核心词在学院/导师公开方向中直接命中"
        if final_level == "strong":
            return base + "，且本科专业与科研证据匹配"
        if final_level == "medium":
            if user_alignment_missing:
                return base + "；个人专业/科研匹配信息待补充，按中等相关保守处理"
            return base + "；个人专业/科研匹配为中等，按中等相关处理"
        return base + "；学院方向匹配但个人专业/科研证据不足，按弱相关保守处理"
    if target_level == "medium":
        return "目标方向邻近词在学院/导师公开研究方向中命中，未直接命中核心方向"
    if target_level == "weak":
        return "仅命中相邻学科或宽泛学院/专业方向，未发现核心或邻近方向证据"
    if not matched_interest:
        return "目标方向未在学院/导师公开研究方向中命中"
    return "目标方向未在学院/导师公开研究方向中命中"


def evaluate_direction_relevance(
    interests: list[str],
    unit_fields: dict[str, Any] | None,
    *,
    user_alignment: str = "unknown",
    user_alignment_evidence: list[str] | None = None,
) -> dict[str, Any]:
    """评估定位单元的方向相关度（多兴趣取最高档，弱/无关不计入命中方向）。"""

    clean_interests = [str(item).strip() for item in (interests or []) if str(item).strip()]
    if not clean_interests:
        return {
            "level": "none",
            "label": LEVEL_LABELS["none"],
            "fit_level": FIT_LEVEL_FOR_DIRECTION["none"],
            "target_level": "none",
            "user_alignment": user_alignment,
            "user_alignment_missing": user_alignment == "unknown",
            "target_info_missing": not any(
                (unit_fields or {}).get(key) for key in ("majors", "research_areas", "mentor_areas")
            ),
            "matched_interest": None,
            "matched_interests": [],
            "weak_related_interests": [],
            "unmatched_interests": [],
            "evidence_terms": [],
            "evidence_sources": [],
            "reason": "未填写目标研究方向，方向相关度暂按无关处理",
            "per_interest": [],
            "user_alignment_evidence": list(user_alignment_evidence or []),
        }

    per_interest: list[dict[str, Any]] = []
    all_target_missing = True
    for interest in clean_interests:
        target = evaluate_target_direction(interest, unit_fields)
        if not target["target_info_missing"]:
            all_target_missing = False
        final_level, user_missing = combine_direction_level(
            target["target_level"],
            user_alignment,
            target_info_missing=target["target_info_missing"],
        )
        per_interest.append(
            {
                "interest": interest,
                "canonical": resolve_canonical_interest(interest) or interest,
                "target_level": target["target_level"],
                "user_alignment": user_alignment,
                "level": final_level,
                "evidence_terms": target["evidence_terms"],
                "evidence_sources": target["evidence_sources"],
                "target_info_missing": target["target_info_missing"],
                "user_alignment_missing": user_missing,
            }
        )

    best = max(per_interest, key=lambda item: (LEVEL_ORDER.get(item["level"], 0), LEVEL_ORDER.get(item["target_level"], 0)))
    matched_interests = [item["interest"] for item in per_interest if item["level"] in {"strong", "medium"}]
    weak_related = [item["interest"] for item in per_interest if item["level"] == "weak"]
    unmatched = [item["interest"] for item in per_interest if item["level"] == "none"]
    evidence_terms: list[str] = []
    evidence_sources: list[str] = []
    for term in best["evidence_terms"]:
        if term not in evidence_terms:
            evidence_terms.append(term)
    for source in best["evidence_sources"]:
        if source not in evidence_sources:
            evidence_sources.append(source)
    target_info_missing = all(item["target_info_missing"] for item in per_interest)
    user_missing = user_alignment == "unknown"
    reason = _reason_text(
        target_level=best["target_level"],
        final_level=best["level"],
        target_info_missing=target_info_missing and best["level"] == "none",
        user_alignment=user_alignment,
        user_alignment_missing=user_missing,
        matched_interest=best["interest"] if best["level"] in {"strong", "medium"} else "",
    )
    return {
        "level": best["level"],
        "label": LEVEL_LABELS.get(best["level"], "无关"),
        "fit_level": FIT_LEVEL_FOR_DIRECTION.get(best["level"], "none"),
        "target_level": best["target_level"],
        "user_alignment": user_alignment,
        "user_alignment_missing": user_missing,
        "target_info_missing": target_info_missing,
        "matched_interest": best["interest"] if best["level"] in {"strong", "medium"} else None,
        "matched_interests": matched_interests,
        "weak_related_interests": weak_related,
        "unmatched_interests": unmatched,
        "evidence_terms": evidence_terms,
        "evidence_sources": evidence_sources,
        "reason": reason,
        "per_interest": per_interest,
        "user_alignment_evidence": list(user_alignment_evidence or []),
    }


def evidence_grounded(term: str, target_text: str) -> bool:
    """校验模型给出的证据词是否能在目标文本中做归一化子串定位（或英文边界匹配）。"""

    raw = str(term or "").strip()
    if not raw or not target_text:
        return False
    normalized = normalize_text(raw)
    if _ASCII_TERM.match(normalized):
        pattern = rf"(?<![a-z0-9]){re.escape(normalized)}(?![a-z0-9])"
        return re.search(pattern, normalize_text(target_text)) is not None
    key = compact_text(raw)
    if len(key) < 2:
        return False
    return key in compact_text(target_text)


def term_in_core_vocabulary(term: str, interest: str) -> bool:
    """判断证据词是否属于该兴趣方向的 core 核心词表。"""

    vocab = direction_vocabulary(interest)
    key = compact_text(term)
    if not key:
        return False
    return any(compact_text(core) == key for core in vocab["core"])


def merge_with_assessment(direction_result: dict[str, Any], assessment: dict[str, Any] | None) -> dict[str, Any]:
    """把 `assess_major_fit` 的档位/证据注入方向结果（供定位服务调用前使用）。"""

    major_fit = (assessment or {}).get("major_fit") or {}
    alignment = str(major_fit.get("band") or "unknown")
    evidence = [str(item) for item in (major_fit.get("evidence") or [])]
    current = dict(direction_result)
    current.setdefault("user_alignment", alignment)
    current["user_alignment_evidence"] = evidence
    return current
