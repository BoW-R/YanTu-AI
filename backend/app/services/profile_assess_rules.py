"""背景评估五维纯规则模块。

只依赖档案字典与标准库，不访问数据库/网络/模型；输出确定性 0-100 定性参考分、
兼容旧客户端的 `level`（strong/medium/weak/unknown）、展示用 `band` 与 `level_label`。
"""
from __future__ import annotations

import re
from typing import Any

RUBRIC_VERSION = "2026-12-rework-v1"
WEIGHTS: dict[str, float] = {
    "academic": 0.30,
    "research": 0.30,
    "major_fit": 0.20,
    "english": 0.10,
    "competition": 0.10,
}
LEVEL_FOR_BAND: dict[str, str] = {
    "strong": "strong",
    "good": "medium",
    "medium": "medium",
    "weak": "weak",
    "unknown": "unknown",
}
LEVEL_LABELS: dict[str, str] = {
    "strong": "强",
    "good": "较高",
    "medium": "中等",
    "weak": "偏弱",
    "unknown": "待补充",
}
BAND_SCORE_HINTS: dict[str, str] = {
    "strong": "满足最高档硬条件",
    "good": "较强但未达到最高档",
    "medium": "达到基础水平",
    "weak": "存在明显短板",
    "unknown": "缺少可判定信息",
}
TIER_LABELS: dict[str, str] = {
    "sci_q1": "SCI/SSCI 一区",
    "sci_q2": "SCI/SSCI 二区",
    "sci_q3": "SCI/SSCI 三区",
    "sci_q4": "SCI 无分区/四区",
    "ccf_a": "CCF A",
    "ccf_b": "CCF B",
    "ccf_c": "CCF C",
    "ei": "EI 会议/期刊",
    "chinese_core": "中文核心",
    "chinese_ordinary": "中文普刊/普通成果",
    "other": "未标注",
}
STATUS_LABELS: dict[str, str] = {
    "published": "已发表/已录用",
    "pending": "在投/审稿中",
    "preparing": "撰写/准备中",
    "unknown": "状态未标注",
}
AUTHOR_LABELS: dict[str, str] = {"lead": "第一/共一/通讯作者", "participant": "参与作者"}
DEPTH_LABELS: dict[str, str] = {"deep": "深入", "regular": "常规", "exploratory": "探索性"}

HIGH_TIERS = {"sci_q1", "sci_q2", "ccf_a", "ccf_b"}
MID_TIERS = {"sci_q3", "sci_q4", "ccf_c", "ei", "chinese_core"}
ORDINARY_TIERS = {"chinese_ordinary", "other"}


def band_for_score(score: float) -> str:
    """按分数段映射档位：strong≥85，good 75–84，medium 60–74，weak<60。"""

    if score >= 85:
        return "strong"
    if score >= 75:
        return "good"
    if score >= 60:
        return "medium"
    return "weak"


def build_dimension(
    score: float,
    band: str,
    summary: str,
    evidence: list[str],
    *,
    weight: float | None = None,
    label_override: str | None = None,
) -> dict[str, Any]:
    """构造维度结果，统一输出 level/band/level_label/score/evidence/weight。"""

    numeric = int(round(max(0.0, min(100.0, float(score)))))
    level = LEVEL_FOR_BAND.get(band, "unknown")
    result: dict[str, Any] = {
        "level": level,
        "band": band,
        "level_label": label_override or LEVEL_LABELS.get(band, "待补充"),
        "summary": summary,
        "evidence": evidence,
        "score": numeric,
    }
    if weight is not None:
        result["weight"] = weight
    return result


def unknown_dimension(summary: str, evidence: list[str] | None = None, *, weight: float | None = None) -> dict[str, Any]:
    return build_dimension(20, "unknown", summary, evidence or [], weight=weight)


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        numeric = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            numeric = float(text)
        except ValueError:
            return None
    else:
        return None
    if numeric != numeric or numeric in (float("inf"), float("-inf")):
        return None
    return numeric


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


# ---------------------------------------------------------------------------
# 学业竞争力（权重 30%）
# ---------------------------------------------------------------------------

def assess_academic(profile: dict[str, Any]) -> dict[str, Any]:
    gpa = _num(profile.get("gpa"))
    scale = _num(profile.get("gpa_scale"))
    if scale is None or scale <= 0:
        scale = 4.0
    rank = _num(profile.get("rank_percent"))

    evidence: list[str] = []
    gpa_score: int | None = None
    gpa_band = ""
    gpa_equiv4: float | None = None
    if gpa is not None and gpa >= 0:
        gpa_equiv4 = round(gpa / scale * 4.0, 2)
        if gpa_equiv4 >= 3.95:
            gpa_score, gpa_band = 96, "强"
        elif gpa_equiv4 >= 3.90:
            gpa_score, gpa_band = 92, "强"
        elif gpa_equiv4 >= 3.60:
            gpa_score, gpa_band = 82, "较高"
        elif gpa_equiv4 >= 3.20:
            gpa_score, gpa_band = 68, "中等"
        else:
            gpa_score, gpa_band = 48, "偏弱"
        raw_gpa = f"{gpa:g}"
        raw_scale = f"{scale:g}"
        evidence.append(
            f"GPA：{raw_gpa}/{raw_scale}（折合 4.0 制约 {gpa_equiv4:.2f}，对应{gpa_band}档）"
        )
    elif gpa is not None:
        evidence.append("GPA 数值无效，未计入学业评分")

    rank_score: int | None = None
    rank_band = ""
    if rank is not None and rank >= 0:
        if rank <= 5:
            rank_score, rank_band = 94, "强"
        elif rank <= 10:
            rank_score, rank_band = 90, "强"
        elif rank <= 20:
            rank_score, rank_band = 82, "较高"
        elif rank <= 30:
            rank_score, rank_band = 68, "中等"
        else:
            rank_score, rank_band = 48, "偏弱"
        evidence.append(f"专业排名：前{rank:g}%（对应{rank_band}档）")
    elif profile.get("rank_percent") is not None:
        evidence.append("专业排名数值无效，未计入学业评分")

    rank_text = _text(profile.get("rank_text"))
    if rank_text:
        evidence.append(f"排名描述：{rank_text}（仅作参考，不单独抬档）")

    scores = [value for value in (gpa_score, rank_score) if value is not None]
    if not scores:
        return unknown_dimension(
            "GPA 与专业排名均未填写，无法评估学业竞争力。",
            evidence,
            weight=WEIGHTS["academic"],
        )
    score = min(scores)
    if gpa_score is not None and rank_score is not None and gpa_score != rank_score:
        evidence.append("GPA 与专业排名需同时达到强档才按强档计算，当前取两者较低档。")

    band = band_for_score(score)
    if band == "strong":
        summary = "GPA 与专业排名达到强档区间（如 3.9/4.0 及以上或排名前 10%），学业竞争力强。"
    elif band == "good":
        summary = "学业表现处于较高区间但未达到最强档（如 3.7/4.0 属于较高而非最强），可结合学院当年细则对照排名与成绩要求。"
    elif band == "medium":
        summary = "学业成绩处于中等区间，需对照学院当年推免细则确认是否达到推荐门槛。"
    else:
        summary = "学业成绩相对偏弱，建议优先提升 GPA/排名并核对学院推荐条件。"
    return build_dimension(score, band, summary, evidence, weight=WEIGHTS["academic"])


# ---------------------------------------------------------------------------
# 科研竞争力（权重 30%）
# ---------------------------------------------------------------------------

def _normalize_tier_from_code(text: str) -> str | None:
    compact = re.sub(r"[\s\-_]+", "", text.lower())
    mapping = {
        "sciq1": "sci_q1", "sci1": "sci_q1", "sci一区": "sci_q1", "sci1区": "sci_q1", "sciq2": "sci_q2",
        "sci2": "sci_q2", "sci二区": "sci_q2", "sci2区": "sci_q2", "sciq3": "sci_q3", "sci3": "sci_q3",
        "sci三区": "sci_q3", "sci3区": "sci_q3", "sciq4": "sci_q4", "sci4": "sci_q4", "sci四区": "sci_q4",
        "sci4区": "sci_q4", "ccfa": "ccf_a", "ccfb": "ccf_b", "ccfc": "ccf_c", "ei": "ei",
        "chinesecore": "chinese_core", "中文核心": "chinese_core", "北大核心": "chinese_core",
        "chineseordinary": "chinese_ordinary", "中文普刊": "chinese_ordinary", "普刊": "chinese_ordinary",
        "other": "other", "未标注": "other", "其他": "other",
    }
    if compact in mapping:
        return mapping[compact]
    return None


def normalize_publication_tier(publication: dict[str, Any]) -> str:
    """规范化论文/会议级别：优先显式 tier，缺失时从 venue/title 保守解析，不猜测 CCF 等级。"""

    explicit = _text(publication.get("tier"))
    if explicit:
        mapped = _normalize_tier_from_code(explicit)
        if mapped:
            return mapped
        combined = explicit.lower()
    else:
        combined = " ".join(
            part for part in (_text(publication.get("venue")), _text(publication.get("title"))) if part
        ).lower()
        if not combined:
            return "other"
        mapped = _normalize_tier_from_code(combined)
        if mapped:
            return mapped
    if not combined:
        return "other"
    if "sci" in combined or "ssci" in combined or "中科院" in combined:
        if re.search(r"一区|1\s*区|q\s*1", combined):
            return "sci_q1"
        if re.search(r"二区|2\s*区|q\s*2", combined):
            return "sci_q2"
        if re.search(r"三区|3\s*区|q\s*3", combined):
            return "sci_q3"
        if re.search(r"四区|4\s*区|q\s*4", combined):
            return "sci_q4"
        # 只写 SCI 而无分区：不判强，按保守的中档处理
        return "sci_q4"
    if "ccf" in combined:
        if re.search(r"ccf[\s\-_]*a|ccf-a|ccfa", combined):
            return "ccf_a"
        if re.search(r"ccf[\s\-_]*b|ccf-b|ccfb", combined):
            return "ccf_b"
        return "ccf_c"
    if re.search(r"(?<![a-z])ei(?![a-z])", combined) or "ei会议" in combined or "ei期刊" in combined:
        return "ei"
    if any(word in combined for word in ("中文核心", "北大核心", "科技核心", "南大核心")):
        return "chinese_core"
    if any(word in combined for word in ("普刊", "省级期刊", "普通期刊", "校级", "课程论文", "普通会议")):
        return "chinese_ordinary"
    if "期刊" in combined or "会议" in combined or "论文" in combined:
        return "other"
    return "other"


def _normalize_publication_status(publication: dict[str, Any]) -> str:
    text = _text(publication.get("status")).lower()
    if not text:
        return "unknown"
    if any(word in text for word in ("已发表", "已录用", "见刊", "已接收", "录用", "接收", "published", "accepted")):
        return "published"
    if any(word in text for word in ("在投", "审稿", "投稿", "待发表", "under review", "submitted", "submission")):
        return "pending"
    if any(word in text for word in ("撰写", "准备中", "待撰写", "drafting", "preparing")):
        return "preparing"
    return "unknown"


def _normalize_authorship(publication: dict[str, Any]) -> str:
    text = _text(publication.get("authorship")).lower()
    if any(word in text for word in ("第一作者", "一作", "共同第一", "共一", "通讯作者", "通讯", "first author", "corresponding")):
        return "lead"
    return "participant"


def _publication_evidence_line(publication: dict[str, Any]) -> str:
    tier = normalize_publication_tier(publication)
    status = _normalize_publication_status(publication)
    authorship = _normalize_authorship(publication)
    title = _text(publication.get("title")) or "未命名成果"
    return f"论文《{title}》：{TIER_LABELS.get(tier, tier)}，{STATUS_LABELS[status]}，{AUTHOR_LABELS[authorship]}"


def _normalize_depth(entry: dict[str, Any]) -> tuple[str, bool]:
    explicit = _text(entry.get("depth")).lower()
    if explicit:
        if any(word in explicit for word in ("深入", "深度", "deep", "high")):
            return "deep", False
        if any(word in explicit for word in ("探索", "入门", "初步", "exploratory", "beginner")):
            return "exploratory", False
        if any(word in explicit for word in ("常规", "一般", "normal", "regular")):
            return "regular", False
    intro = _text(entry.get("project_intro") or entry.get("project_description") or entry.get("intro"))
    contribution = _text(entry.get("contribution") or entry.get("description"))
    substantive = len(re.sub(r"\s+", "", intro + contribution))
    if intro and contribution and substantive >= 80:
        return "deep", True
    return "regular", False


def _research_entries(profile: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in _list(profile.get("research_experiences")):
        if not isinstance(item, dict):
            continue
        if any(_text(item.get(key)) for key in ("title", "project_intro", "project_description", "intro", "contribution", "description")):
            entries.append(item)
    return entries


def _project_entries(profile: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in _list(profile.get("projects_internships")):
        if not isinstance(item, dict):
            continue
        if any(_text(item.get(key)) for key in ("name", "project_intro", "project_description", "description", "contribution")):
            entries.append(item)
    return entries


def assess_research(profile: dict[str, Any]) -> dict[str, Any]:
    publications = [item for item in _list(profile.get("publications")) if isinstance(item, dict)]
    research_entries = _research_entries(profile)
    project_entries = _project_entries(profile)
    weight = WEIGHTS["research"]

    if not publications and not research_entries and not project_entries:
        return unknown_dimension("科研经历与论文情况未填写或暂无，无法确认科研竞争力。", [], weight=weight)

    evidence: list[str] = []
    for publication in publications[:3]:
        evidence.append(_publication_evidence_line(publication))

    depths: list[tuple[str, bool]] = []
    for entry in research_entries:
        depth, inferred = _normalize_depth(entry)
        depths.append((depth, inferred))
    deep_exists = any(depth == "deep" for depth, _ in depths)
    regular_exists = any(depth == "regular" for depth, _ in depths)
    exploratory_exists = any(depth == "exploratory" for depth, _ in depths)
    for entry, (depth, inferred) in zip(research_entries[:2], depths[:2]):
        title = _text(entry.get("title")) or "未命名科研项目"
        suffix = "（按项目介绍与贡献完整度保守推定）" if inferred else ""
        evidence.append(f"科研项目《{title}》：项目深度{ DEPTH_LABELS[depth] }{suffix}")
    if project_entries:
        evidence.append(f"其他项目/实习经历 {len(project_entries)} 项")

    high_published_lead: list[int] = []
    high_published_participant: list[int] = []
    high_pending_count = 0
    high_pending_unknown = 0
    mid_scores: list[int] = []
    ordinary_count = 0

    for publication in publications:
        tier = normalize_publication_tier(publication)
        status = _normalize_publication_status(publication)
        authorship = _normalize_authorship(publication)
        if tier in HIGH_TIERS:
            if status == "published":
                base = 96 if tier in {"sci_q1", "ccf_a"} else 92
                if authorship == "lead":
                    high_published_lead.append(base)
                else:
                    high_published_participant.append(82)
            elif status in {"pending", "preparing"}:
                high_pending_count += 1
            else:
                high_pending_unknown += 1
        elif tier in MID_TIERS:
            base_map = {"sci_q3": 74, "sci_q4": 72, "ccf_c": 72, "ei": 70, "chinese_core": 68}
            base = base_map.get(tier, 68)
            if status != "published":
                base -= 4
            mid_scores.append(max(60, base))
        else:
            ordinary_count += 1

    candidates: list[int] = []
    if high_published_lead:
        best = max(high_published_lead)
        extra = min(4, 2 * (len(high_published_lead) - 1))
        candidates.append(min(100, best + extra))
        evidence.append("已发表/录用高水平论文（SCI Q1/Q2 或 CCF A/B）且为第一/共一/通讯作者，达到强档。")
    if high_published_participant:
        extra = min(2, 2 * (len(high_published_participant) - 1))
        candidates.append(82 + extra)
        evidence.append("有高水平论文但为参与作者，最高按较高档认可，不判强。")
    if high_pending_count:
        if deep_exists:
            candidates.append(82)
            evidence.append("项目深入且存在高水平论文在投/撰写中，按较高档认可（未正式发表，不判强）。")
        else:
            candidates.append(68)
            evidence.append("存在高水平论文在投/撰写中，但项目深度不足，按中等档评估。")
    if high_pending_unknown:
        candidates.append(64)
        evidence.append("存在高水平论文线索但发表状态未明确，保守按中等档评估。")
    if mid_scores:
        base_mid = max(mid_scores)
        extra = min(5, 2 * (max(0, len(mid_scores) - 1)))
        candidates.append(min(74, base_mid + extra))
        if not high_published_lead and not high_published_participant and not high_pending_count:
            evidence.append("当前最高为 EI/中文核心/CCF C/SCI 三区及以下成果，最高按中等档，不判强。")
    if ordinary_count:
        base_ord = 52 + min(7, 2 * max(0, ordinary_count - 1))
        candidates.append(min(59, base_ord))
        if not mid_scores and not high_published_lead and not high_published_participant and not high_pending_count:
            evidence.append("仅有中文普刊/校级/课程论文等普通成果，科研竞争力按偏弱评估。")
    if deep_exists:
        candidates.append(68)
        if not high_published_lead and not high_published_participant and not high_pending_count and not mid_scores and not ordinary_count:
            evidence.append("科研项目较深入，但暂无高水平论文成果，按中等档评估。")
    if regular_exists or project_entries:
        candidates.append(56 if research_entries else 54)
        if not publications:
            evidence.append("科研经验以常规/一般项目为主，建议沉淀可展示的高水平成果。")
    if exploratory_exists and not (regular_exists or deep_exists):
        candidates.append(48)
        if not publications:
            evidence.append("科研项目处于探索性阶段，建议先形成阶段性成果。")

    if not candidates:
        return unknown_dimension("暂无有效科研成果信息，无法确认科研竞争力。", evidence, weight=weight)
    score = max(candidates)
    band = band_for_score(score)
    if band == "strong":
        summary = "已有高水平论文/会议成果（SCI Q1/Q2 或 CCF A/B，一作/共一/通讯），科研竞争力强。"
    elif band == "good":
        summary = "科研项目较深入或高水平成果处于待发表/参与作者状态，科研竞争力为较高但未达强档。"
    elif band == "medium":
        summary = "已有科研经历或一般级别成果（如 EI 会议、中文核心、CCF C 或 SCI 三/四区），但未达到强档高水平论文标准。"
    else:
        summary = "科研经历/成果目前处于基础或普通级别（仅中文普刊/课程论文/探索性项目等），建议沉淀高水平成果。"
    return build_dimension(score, band, summary, evidence, weight=weight)


# ---------------------------------------------------------------------------
# 竞赛竞争力（权重 10%）
# ---------------------------------------------------------------------------

INVALID_AWARDS = {"无", "未获奖", "参与奖", "鼓励奖", "暂无", "无奖项", "未参与"}
HIGHEST_AWARD_WORDS = ("特等奖", "特等", "一等奖", "一等", "金奖", "冠军", "最高奖", "第一名")
SECOND_AWARD_WORDS = ("二等奖", "二等", "银奖", "亚军")
THIRD_AWARD_WORDS = ("三等奖", "三等", "铜奖", "季军", "优秀奖", "优秀", "入围")


def _award_tier(award: str) -> int:
    if any(word in award for word in HIGHEST_AWARD_WORDS):
        return 3
    if any(word in award for word in SECOND_AWARD_WORDS):
        return 2
    if any(word in award for word in THIRD_AWARD_WORDS):
        return 1
    return 0


def _competition_scope(entry: dict[str, Any]) -> str:
    level = _text(entry.get("level"))
    name = _text(entry.get("name"))
    if level:
        if any(word in level for word in ("国家级", "国家", "全国")) and not any(word in level for word in ("省级", "校级", "国际")):
            return "national"
        if "省" in level:
            return "provincial"
        if "校" in level:
            return "school"
        return "other"
    if any(word in name for word in ("国家级", "全国")):
        return "national"
    if "省" in name:
        return "provincial"
    return "other"


def assess_competition(profile: dict[str, Any]) -> dict[str, Any]:
    raw_competitions = _list(profile.get("competitions"))
    weight = WEIGHTS["competition"]
    if not raw_competitions:
        return unknown_dimension("竞赛及获奖情况未填写或暂无。", [], weight=weight)

    seen: set[tuple[str, str, str]] = set()
    valid_entries: list[tuple[dict[str, Any], str, int]] = []
    for item in raw_competitions:
        entry = item if isinstance(item, dict) else {"name": _text(item)}
        name = _text(entry.get("name"))
        award = _text(entry.get("award"))
        level = _text(entry.get("level"))
        if not name and not award:
            continue
        if award in INVALID_AWARDS or any(word in award for word in ("参与奖", "鼓励奖", "未获奖", "未参与")):
            continue
        dedupe_key = (name.lower(), level.lower(), award.lower())
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        valid_entries.append((entry, _competition_scope(entry), _award_tier(award)))

    if not valid_entries:
        return unknown_dimension("竞赛记录暂无有效获奖信息，无法评估竞赛竞争力。", [], weight=weight)

    national = [entry for entry in valid_entries if entry[1] == "national"]
    national_count = len(national)
    national_highest = sum(1 for _entry, _scope, tier in national if tier == 3)
    provincial = [entry for entry in valid_entries if entry[1] == "provincial"]
    provincial_highest = sum(1 for _entry, _scope, tier in provincial if tier == 3)

    evidence: list[str] = []
    for entry, _scope, _tier in valid_entries[:4]:
        name = _text(entry.get("name")) or "未命名竞赛"
        level = _text(entry.get("level")) or "级别未填写"
        award = _text(entry.get("award")) or "奖项未填写"
        evidence.append(f"竞赛：{name}（{level} · {award}）")
    evidence.append(f"有效国家级奖项 {national_count} 项；省级奖项 {len(provincial)} 项")

    if national_count >= 3:
        score = 94
    elif national_count >= 2 and national_highest >= 1:
        score = 92
    elif national_count == 2:
        score = 88
    elif national_count == 1 and national_highest >= 1:
        score = 82
    elif national_count == 1:
        score = 76
    elif provincial_highest >= 1:
        score = min(74, 68 + min(6, 2 * max(0, len(provincial) - 1)))
    elif provincial:
        score = min(59, 56 + min(3, 2 * max(0, len(provincial) - 1)))
    else:
        score = 48

    band = band_for_score(score)
    if band == "strong":
        summary = "已有多项国家级竞赛奖项，竞赛竞争力为强。"
    elif band == "good":
        summary = "已有 1 项国家级奖项，但尚未形成多项国家级积累，竞赛竞争力为较高；竞赛在综合评分中权重较低。"
    elif band == "medium":
        summary = "暂无国家级奖项，仅有省级奖项，竞赛竞争力最高为中等（无国家级奖项不算强）。"
    else:
        summary = "暂无国家级奖项，仅有校级或其他奖项，竞赛竞争力偏弱。"
    return build_dimension(score, band, summary, evidence, weight=weight)


# ---------------------------------------------------------------------------
# 英语能力（权重 10%）
# ---------------------------------------------------------------------------

def assess_english(profile: dict[str, Any]) -> dict[str, Any]:
    cet4 = _num(profile.get("cet4"))
    cet6 = _num(profile.get("cet6"))
    weight = WEIGHTS["english"]
    evidence: list[str] = []
    if cet4 is not None and cet4 > 0:
        evidence.append(f"CET-4：{cet4:g}")
    if cet6 is not None and cet6 > 0:
        evidence.append(f"CET-6：{cet6:g}")

    if cet6 is not None and cet6 > 0:
        if cet6 >= 550:
            score = 90
            summary = "CET-6 达到 550 分以上强档区间，英语能力为强。"
            evidence.append("CET-6 ≥550，达到强档（高于 425 基本线与 550 强档线）。")
        elif cet6 >= 500:
            score = 82
            summary = "CET-6 位于 500–549 区间，英语能力较高，未达到 550 强档。"
            evidence.append("CET-6 位于 500–549 较高区间，高于 425 基本线但未达 550 强档线。")
        elif cet6 >= 425:
            score = 68
            summary = "CET-6 达到 425 基本线但位于 425–499 区间，英语能力中等。"
            evidence.append("CET-6 位于 425–499 区间，达到 425 基本线，未达到 500/550 更高档位。")
        else:
            score = 45
            summary = "CET-6 低于 425 基本线，英语能力偏弱。"
            evidence.append("CET-6 低于 425 基本线。")
        band = band_for_score(score)
        return build_dimension(score, band, summary, evidence, weight=weight)

    if cet4 is not None and cet4 > 0:
        if cet4 >= 550:
            score = 62
            summary = "未填写 CET-6，CET-4 达到 550 以上，英语能力按中等评估。"
            evidence.append("无 CET-6；CET-4 ≥550。")
        elif cet4 >= 425:
            score = 55
            summary = "未填写 CET-6，CET-4 达到 425 基本线但未达 550，英语能力偏弱。"
            evidence.append("无 CET-6；CET-4 位于 425–549 区间。")
        else:
            score = 40
            summary = "未填写 CET-6，CET-4 低于 425 基本线，英语能力偏弱。"
            evidence.append("无 CET-6；CET-4 低于 425 基本线。")
        return build_dimension(score, band_for_score(score), summary, evidence, weight=weight)

    return unknown_dimension("四六级成绩未填写，无法评估英语能力。", evidence, weight=weight)


# ---------------------------------------------------------------------------
# 专业匹配（权重 20%）
# ---------------------------------------------------------------------------

MAJOR_DOMAIN_KEYWORDS: list[tuple[str, list[str]]] = [
    ("rail_transit", ["轨道交通信号与控制", "轨道交通", "铁道信号", "铁路信号", "交通运输", "交通工程"]),
    ("cs_ai", ["计算机科学与技术", "计算机", "软件工程", "软件", "人工智能", "数据科学", "大数据", "智能科学", "网络空间安全", "信息安全"]),
    ("automation", ["控制科学与工程", "控制科学", "控制工程", "自动化", "机器人工程", "智能控制", "测控技术与仪器"]),
    ("electronic", ["电子信息", "通信工程", "通信", "电子科学", "集成电路", "电子工程", "微电子", "光电信息"]),
    ("mechanical", ["机械设计制造及其自动化", "机械工程", "智能制造", "机械", "机电", "车辆工程", "车辆"]),
    ("math", ["数学与应用数学", "信息与计算科学", "应用数学", "统计学", "数学", "统计"]),
]

INTEREST_DOMAIN_KEYWORDS: list[tuple[str, list[str]]] = [
    ("embodied_ai", ["具身智能", "机器人学习", "智能机器人", "机器人", "机械臂", "移动机器人", "具身", "embodied", "robot"]),
    ("ai_ml", ["人工智能", "机器学习", "深度学习", "计算机视觉", "自然语言处理", "大语言模型", "大模型", "强化学习", "数据挖掘", "模式识别", "推荐系统"]),
    ("control", ["智能控制", "自动控制", "控制科学与工程", "控制理论", "最优控制", "模型预测控制", "控制系统", "控制算法"]),
    ("rail_transit", ["轨道交通", "铁道信号", "铁路信号", "高速铁路", "铁路", "铁道", "列车", "高铁", "列控"]),
    ("electronic", ["电子信息", "通信工程", "无线通信", "信号处理", "射频", "通信", "集成电路", "芯片", "电子科学"]),
    ("mechanical", ["机械工程", "智能制造", "车辆工程", "机械", "机电", "车辆"]),
    ("math", ["数学", "统计", "概率论", "数值分析", "优化理论", "随机过程", "应用数学"]),
]

# 行=专业主域，列=兴趣域
MAJOR_INTEREST_MATRIX: dict[str, dict[str, int]] = {
    "cs_ai": {"ai_ml": 90, "embodied_ai": 90, "control": 78, "rail_transit": 45, "electronic": 78, "mechanical": 65, "math": 70},
    "automation": {"ai_ml": 72, "embodied_ai": 78, "control": 88, "rail_transit": 72, "electronic": 70, "mechanical": 75, "math": 62},
    "rail_transit": {"ai_ml": 35, "embodied_ai": 35, "control": 65, "rail_transit": 90, "electronic": 58, "mechanical": 55, "math": 50},
    "electronic": {"ai_ml": 72, "embodied_ai": 68, "control": 75, "rail_transit": 58, "electronic": 88, "mechanical": 60, "math": 62},
    "mechanical": {"ai_ml": 58, "embodied_ai": 72, "control": 72, "rail_transit": 60, "electronic": 58, "mechanical": 88, "math": 55},
    "math": {"ai_ml": 72, "embodied_ai": 68, "control": 60, "rail_transit": 45, "electronic": 55, "mechanical": 50, "math": 90},
    "other": {"ai_ml": 30, "embodied_ai": 30, "control": 30, "rail_transit": 30, "electronic": 30, "mechanical": 30, "math": 30},
}

DOMAIN_LABELS: dict[str, str] = {
    "cs_ai": "计算机/软件/人工智能",
    "automation": "自动化/控制/机器人工程",
    "rail_transit": "轨道交通/铁路信号",
    "electronic": "电子信息/通信",
    "mechanical": "机械/机电/车辆",
    "math": "数学/统计",
    "other": "其他/未识别",
    "ai_ml": "人工智能/机器学习",
    "embodied_ai": "具身智能/机器人学习",
    "control": "控制/智能控制",
}

NEIGHBOR_DOMAINS: dict[str, set[str]] = {
    "embodied_ai": {"ai_ml", "control", "mechanical"},
    "ai_ml": {"embodied_ai", "control", "math"},
    "control": {"embodied_ai", "ai_ml", "electronic", "mechanical"},
    "rail_transit": {"control", "electronic"},
    "electronic": {"ai_ml", "control", "math"},
    "mechanical": {"embodied_ai", "control"},
    "math": {"ai_ml"},
}

GENERIC_EVIDENCE_WORDS = {"控制", "信号", "系统", "工程", "技术", "科学", "与", "及", "研究", "设计"}


def _normalize_text(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(_text(item) for item in value if _text(item)).lower()
    return _text(value).lower()


def _classify_major(major: str) -> str:
    normalized = re.sub(r"\s+", "", major.lower())
    if not normalized:
        return "other"
    candidates: list[tuple[int, int, str]] = []
    order = 0
    for domain, keywords in MAJOR_DOMAIN_KEYWORDS:
        for keyword in keywords:
            key = re.sub(r"\s+", "", keyword.lower())
            if key and key in normalized:
                candidates.append((len(key), -order, domain))
            order += 1
    if not candidates:
        return "other"
    candidates.sort(reverse=True)
    return candidates[0][2]


def _classify_interests(interests: list[str] | str) -> tuple[set[str], list[str]]:
    texts = interests if isinstance(interests, list) else [interests]
    domains: set[str] = set()
    keywords: list[str] = []
    for text in texts:
        normalized = re.sub(r"\s+", "", _text(text).lower())
        if not normalized:
            continue
        matched = False
        for domain, words in INTEREST_DOMAIN_KEYWORDS:
            for keyword in words:
                key = re.sub(r"\s+", "", keyword.lower())
                if key and key in normalized:
                    domains.add(domain)
                    keywords.append(key)
                    matched = True
        if not matched:
            continue
    # 去重并长词优先
    unique_keywords = sorted(set(keywords), key=len, reverse=True)
    return domains, unique_keywords


def _evidence_entries(profile: dict[str, Any]) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for item in _list(profile.get("research_experiences")):
        if not isinstance(item, dict):
            continue
        label = _text(item.get("title")) or "科研经历"
        text = " ".join(
            _text(item.get(key))
            for key in ("title", "project_intro", "project_description", "intro", "contribution", "description")
            if _text(item.get(key))
        )
        if text.strip():
            entries.append((label, text.lower()))
    for item in _list(profile.get("publications")):
        if not isinstance(item, dict):
            continue
        label = _text(item.get("title")) or "论文成果"
        text = " ".join(_text(item.get(key)) for key in ("title", "venue") if _text(item.get(key)))
        if text.strip():
            entries.append((label, text.lower()))
    for item in _list(profile.get("projects_internships")):
        if not isinstance(item, dict):
            continue
        label = _text(item.get("name")) or "项目经历"
        text = " ".join(
            _text(item.get(key))
            for key in ("name", "project_intro", "project_description", "description", "contribution")
            if _text(item.get(key))
        )
        if text.strip():
            entries.append((label, text.lower()))
    return entries


def _domain_keyword_set(domain: str, *, include_generic: bool = False) -> list[str]:
    for name, words in INTEREST_DOMAIN_KEYWORDS:
        if name == domain:
            result = []
            for word in words:
                key = re.sub(r"\s+", "", word.lower())
                if not key:
                    continue
                if not include_generic and key in GENERIC_EVIDENCE_WORDS:
                    continue
                result.append(key)
            return result
    return []


def assess_major_fit(profile: dict[str, Any]) -> dict[str, Any]:
    weight = WEIGHTS["major_fit"]
    major = _text(profile.get("major"))
    raw_interests = profile.get("interests")
    interests = [item for item in raw_interests if _text(item)] if isinstance(raw_interests, list) else ([raw_interests] if _text(raw_interests) else [])
    if not major and not interests:
        return unknown_dimension("专业与目标研究方向未填写完整。", [], weight=weight)
    if not interests:
        return unknown_dimension(
            "未填写感兴趣的研究方向，暂无法判断专业匹配度。",
            [f"专业：{major}"] if major else [],
            weight=weight,
        )

    interest_domains, interest_keywords = _classify_interests(interests)
    major_domain = _classify_major(major) if major else "other"
    major_label = DOMAIN_LABELS.get(major_domain, major_domain)
    interest_labels = "、".join(DOMAIN_LABELS.get(domain, domain) for domain in sorted(interest_domains)) or DOMAIN_LABELS["other"]
    evidence: list[str] = [f"本科专业：{major or '未填写'}（主域：{major_label}）", f"兴趣方向：{'、'.join(_text(item) for item in interests)}（域：{interest_labels}）"]

    evidence_entries = _evidence_entries(profile)
    direct_hits: list[str] = []
    neighbor_hit = False
    if interest_domains:
        target_direct_keywords = {
            domain: _domain_keyword_set(domain) for domain in interest_domains
        }
        neighbor_keywords: set[str] = set()
        for domain in interest_domains:
            for neighbor in NEIGHBOR_DOMAINS.get(domain, set()):
                if neighbor in interest_domains:
                    continue
                neighbor_keywords.update(_domain_keyword_set(neighbor))
        for label, text in evidence_entries:
            if any(keyword and keyword in text for keywords in target_direct_keywords.values() for keyword in keywords):
                direct_hits.append(label)
            elif neighbor_keywords and any(keyword and keyword in text for keyword in neighbor_keywords):
                neighbor_hit = True

    direct_count = len(direct_hits)
    if direct_count >= 2:
        research_score = 92
    elif direct_count == 1:
        research_score = 88
    elif neighbor_hit:
        research_score = 74
    else:
        research_score = 0

    if not major:
        if direct_count >= 2:
            score = min(78, round(0.55 * research_score + 4))
            evidence.append(f"本科专业未填写，仅依据科研经历评估：{direct_count} 条直接相关科研证据（{ '、'.join(direct_hits[:3]) }）。")
            evidence.append(f"综合计算：0.55 × {research_score} + 4 = {score}，最高不超过 78。")
            band = band_for_score(score)
            return build_dimension(
                score,
                band,
                "本科专业未填写，仅依据与兴趣方向直接相关的本科科研经历评估匹配度。",
                evidence,
                weight=weight,
            )
        evidence.append("本科专业未填写且直接相关科研证据不足 2 条，暂不编造专业匹配结论。")
        return unknown_dimension("本科专业未填写，暂无法判断专业匹配度。", evidence, weight=weight)

    if not interest_domains:
        major_base = 28
        evidence.append("兴趣方向未识别到明确学科域，专业基础分按保守值 28 计。")
    else:
        bases: list[int] = []
        for domain in interest_domains:
            base = MAJOR_INTEREST_MATRIX.get(major_domain, MAJOR_INTEREST_MATRIX["other"]).get(domain, 30)
            # 专业与兴趣存在直接文本命中时按 90 分处理
            for keyword in interest_keywords:
                if len(keyword) >= 2 and keyword in re.sub(r"\s+", "", major.lower()):
                    base = max(base, 90)
                    break
            bases.append(base)
        major_base = max(bases) if bases else 28
    lower_interest = "、".join(
        f"{DOMAIN_LABELS.get(domain, domain)}={MAJOR_INTEREST_MATRIX.get(major_domain, MAJOR_INTEREST_MATRIX['other']).get(domain, 30)}"
        for domain in sorted(interest_domains)
    ) or "未识别=28"
    evidence.append(f"专业主域 × 兴趣域基础分：{major_base}（{major_label} × {lower_interest}）")
    if direct_count:
        evidence.append(f"本科科研证据：命中 {direct_count} 条直接相关条目（{'、'.join(direct_hits[:3])}），科研证据分 {research_score}。")
    elif neighbor_hit:
        evidence.append(f"本科科研证据：仅命中邻近领域关键词，科研证据分 {research_score}。")
    else:
        evidence.append("本科科研证据：未命中与兴趣方向直接相关的科研/论文/项目关键词，科研证据分 0。")

    combined = round(0.45 * major_base + 0.55 * research_score)
    if direct_count >= 2:
        combined += 4
    score = max(major_base, min(90, combined))
    evidence.append(
        f"综合计算：0.45 × {major_base} + 0.55 × {research_score}"
        + (" + 4（直接相关科研证据 ≥2 条）" if direct_count >= 2 else "")
        + f" = {combined}；最终取 {score}。"
    )
    band = band_for_score(score)
    if band == "strong":
        summary = "本科专业与目标方向高度相关，且科研工作与兴趣方向匹配。"
    elif band == "good":
        summary = "本科专业或本科科研工作与目标方向有较高匹配度。"
    elif band == "medium":
        summary = "本科专业与兴趣方向部分相关，或本科科研证据可部分补足匹配度。"
    else:
        summary = "本科专业与兴趣方向相关性较低，且暂未发现直接相关的本科科研证据。"
    return build_dimension(score, band, summary, evidence, weight=weight)


# ---------------------------------------------------------------------------
# 综合评分与权重
# ---------------------------------------------------------------------------

def assess_overall(dimensions: dict[str, dict[str, Any]], completeness: float) -> dict[str, Any]:
    weighted_score = round(
        WEIGHTS["academic"] * dimensions["academic"]["score"]
        + WEIGHTS["research"] * dimensions["research"]["score"]
        + WEIGHTS["major_fit"] * dimensions["major_fit"]["score"]
        + WEIGHTS["english"] * dimensions["english"]["score"]
        + WEIGHTS["competition"] * dimensions["competition"]["score"]
    )
    unknown_count = sum(1 for key in WEIGHTS if dimensions[key]["level"] == "unknown")
    strong_count = sum(1 for key in WEIGHTS if dimensions[key].get("band") == "strong")
    evidence = [
        f"档案完整度：{round(completeness * 100)}%",
        f"较强维度数：{strong_count}",
        f"未知维度数：{unknown_count}",
        "综合权重：学业 30% · 科研 30% · 专业匹配 20% · 英语 10% · 竞赛 10%",
    ]
    if unknown_count:
        evidence.append("缺失维度按 20 分计入")
    if completeness < 0.4 or unknown_count >= 3:
        evidence.append("档案不完整，综合等级暂标为待补充（加权分数仅供参考）。")
        return build_dimension(
            weighted_score,
            "unknown",
            "档案完整度不足，暂给出有限结论；请先补充关键字段。",
            evidence,
            weight=1.0,
        )
    band = band_for_score(weighted_score)
    if band == "strong":
        summary = "学业与科研等核心维度表现较强，具备进一步定位与申请准备的基础；可结合学院与目标院校公开文件逐项对照。"
    elif band == "good":
        summary = "整体处于较高区间但未达到最强档，可结合学院推免细则与目标院校条件明确提升重点。"
    elif band == "medium":
        summary = "整体处于中等区间，需结合学院推免细则与目标院校条件进一步明确提升重点。"
    else:
        summary = "目前存在明显短板，建议优先提升学业排名并补齐科研/英语等关键条件。"
    return build_dimension(weighted_score, band, summary, evidence, weight=1.0)


def assess_profile(profile: dict[str, Any], completeness: float) -> dict[str, dict[str, Any]]:
    """按新规则计算五维与综合评估结果（纯函数，无副作用）。"""

    dimensions: dict[str, dict[str, Any]] = {
        "academic": assess_academic(profile),
        "research": assess_research(profile),
        "competition": assess_competition(profile),
        "english": assess_english(profile),
        "major_fit": assess_major_fit(profile),
    }
    dimensions["overall"] = assess_overall(dimensions, completeness)
    return dimensions
