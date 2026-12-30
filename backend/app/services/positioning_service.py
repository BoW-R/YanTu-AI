"""保研院校定位服务（冲刺 / 匹配 / 拓展，定性分组，不输出精确录取概率）。

本轮优化：
- 背景竞争力直接复用背景评估五维规则（GPA/排名分档、论文分区/会议级别、国家级竞赛、专业匹配）；
- 方向相关度按 强/中/弱/无关 四级分级，结合本科专业与科研经历匹配；
- 学院当年/去年推免政策本地优先 + 进程内缓存优先 + 优先级排队在线核验，预算内扩大覆盖，
  未核验/失败/未排上一律给中性缺口，不把未核验当作满足或负面；
- 已配置大模型时参与方向歧义裁决与政策软条款核对，结构化输出校验通过才采用，
  未配置/超时/异常/输出非法时按规则降级并标注依据来源；
- 仍以「学校+学院」为定位单元，保留 reach/match/safe_or_expand 三组键与既有字段，
  不新增概率/百分比字段或文案，不强制三组均衡，不写回知识库数据。
"""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy.orm import Session

from app.knowledge.loader import get_loader
from app.knowledge.retrievers import retrieve_college_policies, search_universities
from app.services import (
    college_com_service,
    positioning_basis,
    positioning_direction,
    positioning_llm_decision,
    progress_service,
)
from app.services.admissions_service import SCHOOL_211_EXTRA, SCHOOL_985, base_school_name
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import flags_from_citations
from app.services.narrative import generate_narrative
from app.services.policy_verification_service import (
    apply_validated_soft_matches,
    evaluate_policy_match,
    get_cached_policy_verification,
    policy_entry_urls,
    policy_ref_from_wrapped,
    queued_verification_result,
    verify_college_policy,
)
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import completeness_from_dict, get_profile
from app.services.runtime_config_service import get_effective_settings


def _normalize(value: str) -> str:
    """小写并去首尾空白的字符串归一化工具。"""

    return str(value or "").strip().lower()


TOP2_SCHOOLS = {"北京大学", "清华大学"}
C9_SCHOOLS = {
    "复旦大学", "上海交通大学", "南京大学", "浙江大学", "中国科学技术大学",
    "哈尔滨工业大学", "西安交通大学",
}
ELITE_RESEARCH_SCHOOLS = {"中国科学院大学", "上海科技大学", "南方科技大学"}
SCHOOL_LEVEL_LABELS = {5: "清北", 4: "C9/华五/中科院", 3: "其他 985", 2: "211/双一流", 1: "其他院校"}
SCHOOL_REQUIRED_SCORES = {5: 94, 4: 86, 3: 76, 2: 64, 1: 52}
POSITIONING_RULE_VERSION = "2026-12-positioning-v2"
DEFAULT_MAX_ONLINE_POLICY_VERIFICATIONS = 12
DEFAULT_ONLINE_POLICY_TOTAL_BUDGET_SECONDS = 15.0
DEFAULT_ONLINE_POLICY_COLLEGE_BUDGET_SECONDS = 5.0
# 兼容旧常量名（新流程实际从运行时配置读取）
MAX_ONLINE_POLICY_VERIFICATIONS = DEFAULT_MAX_ONLINE_POLICY_VERIFICATIONS
ONLINE_POLICY_TOTAL_BUDGET_SECONDS = DEFAULT_ONLINE_POLICY_TOTAL_BUDGET_SECONDS

ALL_DIRECTION_TERMS = sorted(
    {
        term
        for data in positioning_direction.DIRECTION_TAXONOMY.values()
        for term in [*(data.get("core") or []), *(data.get("near") or [])]
    },
    key=len,
    reverse=True,
)


def _clean_mentor_terms(values: list[Any]) -> list[str]:
    """把导师公开主页的研究方向压缩为可供跨学院匹配的干净术语列表。"""

    import re

    terms: list[str] = []
    for value in values or []:
        for part in re.split(r"[,，、;；/\n]+", str(value or "")):
            part = re.sub(r"^\s*(?:\d+[.、)）]|[（(]?\d+[)）])\s*", "", part)
            part = re.sub(r"^(?:主要)?(?:研究方向|研究领域|研究兴趣)\s*[:：]?\s*", "", part)
            part = re.sub(r"\s+", " ", part).strip(" .。;；:：")
            if not part:
                continue
            if len(part) > 24:
                hits = [term for term in ALL_DIRECTION_TERMS if term in part]
                terms.extend(hits[:8])
            elif 2 <= len(part) <= 24 and not re.search(r"官方微信公众号|版权内容|电话|邮箱|地址|欢迎|招生简章|二维码", part):
                terms.append(part)
    return list(dict.fromkeys(terms))[:80]


def _mentor_college_index(loader: Any) -> dict[str, dict[str, list[str]]]:
    """从导师公开信息中建立 学校→学院→研究方向 索引，补充院校条目缺失的跨学院方向数据。"""

    index: dict[str, dict[str, list[str]]] = {}
    try:
        mentors = loader.datasets.get("mentors") or []
    except Exception:  # noqa: BLE001
        return index
    for item in mentors:
        school = str(getattr(item, "school", "") or "").strip()
        college = str(getattr(item, "college", "") or "其他院系").strip()
        if not school:
            continue
        school = _normalize(base_school_name(school))
        terms = _clean_mentor_terms(list(getattr(item, "research_interests", []) or []))
        if not terms:
            continue
        bucket = index.setdefault(school, {}).setdefault(college, [])
        for term in terms:
            if term not in bucket and len(bucket) < 80:
                bucket.append(term)
    return index


def _enrich_school_data(data: dict[str, Any], school: str, mentor_index: dict[str, dict[str, list[str]]]) -> dict[str, Any]:
    """把导师公开方向合并进院校学院列表，并保留 `mentor_research_areas` 来源标记。"""

    enriched = dict(data or {})
    colleges = [dict(college) for college in (enriched.get("colleges") or []) if isinstance(college, dict)]
    by_name = {_normalize(college.get("college")): college for college in colleges if college.get("college")}
    school_key = _normalize(base_school_name(school))
    for college_name, terms in (mentor_index.get(school_key) or {}).items():
        key = _normalize(college_name)
        if not key or not terms:
            continue
        if key in by_name:
            target = by_name[key]
            existing = [str(x) for x in (target.get("research_areas") or [])]
            existing_mentor = [str(x) for x in (target.get("mentor_research_areas") or [])]
            target["mentor_research_areas"] = list(dict.fromkeys([*existing_mentor, *terms]))[:80]
            target["research_areas"] = list(dict.fromkeys([*existing, *terms]))[:100]
        else:
            target = {
                "college": college_name,
                "majors": [],
                "research_areas": terms[:80],
                "mentor_research_areas": terms[:80],
                "admission_conditions_summary": None,
                "application_materials": [],
                "notes": "研究方向由导师公开主页汇总，仅供方向匹配参考。",
                "policy_url": None,
                "policy_title": None,
                "last_verified_at": None,
            }
            colleges.append(target)
            by_name[key] = target
    enriched["colleges"] = colleges
    return enriched


def _school_difficulty(school: str, data: dict[str, Any] | None = None) -> int:
    """按学校层次给出 1-5 难度等级；只用于申请梯度，不作为录取概率。"""

    name = base_school_name(school)
    if name in TOP2_SCHOOLS:
        return 5
    if name in C9_SCHOOLS:
        return 4
    if name in ELITE_RESEARCH_SCHOOLS:
        return 4
    if name in SCHOOL_985:
        return 3
    if name in SCHOOL_211_EXTRA:
        return 2
    tags = " ".join(str(x) for x in ((data or {}).get("tier_tags") or []))
    if any(marker in tags for marker in ("985", "211", "双一流")):
        return 2
    return 1


def _school_group(profile_score_value: int, difficulty: int) -> tuple[str, int, int]:
    """兼容旧单测：按背景参考分与院校门槛确定基础分组（新流程使用 `_synthesize_group`）。"""

    required = SCHOOL_REQUIRED_SCORES.get(difficulty, 52)
    gap = profile_score_value - required
    if gap <= -4:
        return "reach", required, gap
    if gap < 10:
        return "match", required, gap
    return "safe_or_expand", required, gap


def _valid_http_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if text.startswith(("http://", "https://")) and len(text) <= 500 and " " not in text:
        return text
    return None


def _dedupe_strings(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _direction_fields_for_college(college_data: dict[str, Any] | None) -> dict[str, Any]:
    """提取方向匹配所需字段，并区分学院自有方向与导师公开方向来源。"""

    data = college_data or {}
    areas = [str(x).strip() for x in (data.get("research_areas") or []) if str(x).strip()]
    mentor_areas = [str(x).strip() for x in (data.get("mentor_research_areas") or []) if str(x).strip()]
    if mentor_areas:
        mentor_set = set(mentor_areas)
        explicit_areas = [area for area in areas if area not in mentor_set]
    else:
        explicit_areas = areas
    return {
        "college_name": str(data.get("college") or "").strip(),
        "majors": [str(x).strip() for x in (data.get("majors") or []) if str(x).strip()],
        "research_areas": explicit_areas,
        "mentor_areas": mentor_areas,
    }


def _differentiate_school(
    *,
    school: str,
    data: dict[str, Any],
    interests: list[str],
    profile_gaps: list[str],
    direction_result: dict[str, Any] | None = None,
    user_alignment: str = "unknown",
    user_alignment_evidence: list[str] | None = None,
) -> dict[str, Any]:
    """基于真实公开字段计算差异化优势、缺口、缺失字段与方向相关度分级。"""

    colleges = [c for c in (data.get("colleges") or []) if isinstance(c, dict)]
    if direction_result is None:
        if len(colleges) == 1:
            fields = _direction_fields_for_college(colleges[0])
        elif not colleges:
            fields = {"college_name": "", "majors": [], "research_areas": [], "mentor_areas": []}
        else:
            fields = {
                "college_name": " ".join(str(c.get("college") or "") for c in colleges),
                "majors": [str(x) for c in colleges for x in (c.get("majors") or [])],
                "research_areas": [str(x) for c in colleges for x in (c.get("research_areas") or [])],
                "mentor_areas": [],
            }
        direction_result = positioning_direction.evaluate_direction_relevance(
            interests,
            fields,
            user_alignment=user_alignment,
            user_alignment_evidence=user_alignment_evidence,
        )

    matched_college_objects: list[dict[str, Any]] = []
    matched_college_names: list[str] = []
    all_majors: list[str] = []
    all_areas: list[str] = []
    admission_summaries: list[str] = []
    materials_all: list[str] = []
    notes_all: list[str] = []
    policy_titles: list[str] = []
    policy_urls: list[str] = []
    last_verified: list[str] = []

    for college in colleges:
        college_name = str(college.get("college") or "").strip()
        majors = [str(x).strip() for x in (college.get("majors") or []) if str(x).strip()]
        areas = [str(x).strip() for x in (college.get("research_areas") or []) if str(x).strip()]
        all_majors.extend(majors)
        all_areas.extend(areas)
        if len(colleges) == 1 and direction_result is not None:
            college_direction = direction_result
        else:
            college_direction = positioning_direction.evaluate_direction_relevance(
                interests,
                _direction_fields_for_college(college),
                user_alignment=user_alignment,
                user_alignment_evidence=user_alignment_evidence,
            )
        college_matched = college_direction.get("level") in {"strong", "medium"}
        if college_matched and college_name:
            matched_college_names.append(college_name)
            if len(matched_college_objects) < 12:
                matched_college_objects.append({
                    "college": college_name,
                    "majors": majors,
                    "research_areas": areas[:20],
                    "matched": True,
                    "direction_level": college_direction.get("level"),
                    "notes": str(college.get("notes") or "").strip() or None,
                    "policy_title": str(college.get("policy_title") or "").strip() or None,
                    "policy_url": _valid_http_url(college.get("policy_url")),
                    "last_verified_at": str(college.get("last_verified_at") or "").strip() or None,
                })
        notes = str(college.get("notes") or "").strip()
        policy_url = _valid_http_url(college.get("policy_url"))
        policy_title = str(college.get("policy_title") or "").strip()
        last_verified_at = str(college.get("last_verified_at") or "").strip() or None
        if college.get("admission_conditions_summary"):
            admission_summaries.append(str(college["admission_conditions_summary"]).strip())
        for material in college.get("application_materials") or []:
            text = str(material).strip()
            if text:
                materials_all.append(text)
        if notes:
            notes_all.append(notes)
        if policy_title:
            policy_titles.append(policy_title)
        if policy_url:
            policy_urls.append(policy_url)
        if last_verified_at:
            last_verified.append(last_verified_at)

    admission_summaries = _dedupe_strings(admission_summaries)
    materials = _dedupe_strings(materials_all)
    notes_all = _dedupe_strings(notes_all)
    policy_urls = _dedupe_strings(policy_urls)
    all_majors = _dedupe_strings(all_majors)
    all_areas = _dedupe_strings(all_areas)
    application_conditions = "；".join(admission_summaries[:2]) if admission_summaries else None
    has_conditions = bool(application_conditions)
    has_materials = bool(materials)
    has_notes = bool(notes_all)
    has_policy_url = bool(policy_urls)
    has_college_info = any(majors or areas for majors, areas in [(c.get("majors") or [], c.get("research_areas") or []) for c in colleges])
    has_public_feature = has_conditions or has_materials or has_notes or has_policy_url or has_college_info
    data_status = "complete" if has_conditions and has_materials else "partial" if has_public_feature else "missing"

    missing_fields: list[str] = []
    if not has_conditions:
        missing_fields.append("application_conditions")
    if not has_materials:
        missing_fields.append("materials")
    if not has_notes:
        missing_fields.append("college_notes")
    if not has_policy_url:
        missing_fields.append("policy_url")
    if not colleges:
        missing_fields.append("colleges")

    school_highlights: list[str] = []
    region = str(data.get("region") or "").strip()
    if region:
        school_highlights.append(f"所在地区：{region}")
    tier_tags = _dedupe_strings([str(x) for x in (data.get("tier_tags") or [])])
    if tier_tags:
        school_highlights.append("院校层次标签：" + "、".join(tier_tags))
    campus = str(data.get("campus") or "").strip()
    if campus:
        school_highlights.append(f"校区信息：{campus}")
    for college in colleges[:8]:
        college_name = str(college.get("college") or "").strip()
        areas = [str(x).strip() for x in (college.get("research_areas") or []) if str(x).strip()]
        majors = [str(x).strip() for x in (college.get("majors") or []) if str(x).strip()]
        if college_name and (areas or majors):
            detail = "、".join(_dedupe_strings(areas + majors)[:6])
            school_highlights.append(f"公开学院：{college_name}（{detail}）")

    matched_interests = list(direction_result.get("matched_interests") or [])
    weak_related = list(direction_result.get("weak_related_interests") or [])
    unmatched_interests = list(direction_result.get("unmatched_interests") or [])
    target_info_missing = bool(direction_result.get("target_info_missing"))

    school_specific_advantages: list[str] = []
    for interest in matched_interests[:4]:
        level_label = direction_result.get("label") or "相关"
        school_specific_advantages.append(
            f"目标方向『{interest}』与「{school}」公开学院/导师研究方向相关（{level_label}）"
        )
    if matched_college_names:
        school_specific_advantages.append(f"匹配学院：{'、'.join(_dedupe_strings(matched_college_names)[:6])}")
    if has_conditions:
        summary_text = application_conditions if len(application_conditions) <= 140 else application_conditions[:140] + "…"
        school_specific_advantages.append(f"该校公开申请条件：{summary_text}")
    if has_materials:
        school_specific_advantages.append(f"该校公开申请材料：{'、'.join(materials[:10])}")
    if has_notes:
        note_text = notes_all[0] if len(notes_all[0]) <= 140 else notes_all[0][:140] + "…"
        school_specific_advantages.append(f"该校公开备注：{note_text}")
    if policy_titles:
        school_specific_advantages.append(f"该校提供公开政策入口：{policy_titles[0]}")
    if not school_specific_advantages:
        school_specific_advantages.append(f"「{school}」暂未公开可匹配的方向、申请条件或材料，需打开来源页面进一步核对")

    school_specific_gaps: list[str] = []
    if target_info_missing and not matched_interests:
        school_specific_gaps.append("公开信息暂未收录该学院研究方向，无法判断是否匹配（建议打开官网核对）")
    elif interests and not matched_interests:
        if weak_related:
            school_specific_gaps.append(f"兴趣方向『{'、'.join(weak_related[:4])}』与「{school}」仅相邻学科弱相关，建议核对具体学院/导师方向")
        else:
            school_specific_gaps.append(f"目标方向『{'、'.join(str(i) for i in interests[:4])}』未在「{school}」公开学院/导师方向中直接命中，建议核对学院/导师方向")
    if unmatched_interests and matched_interests:
        school_specific_gaps.append(f"兴趣方向『{'、'.join(unmatched_interests[:4])}』未在「{school}」公开学院/导师方向中命中")
    if not colleges:
        school_specific_gaps.append(f"「{school}」暂未收录学院与研究方向信息")
    if not has_conditions:
        school_specific_gaps.append(f"「{school}」暂未收录公开申请条件，请打开来源页面查看学院通知")
    if not has_materials:
        school_specific_gaps.append(f"「{school}」暂未收录申请材料清单")
    if not has_policy_url:
        school_specific_gaps.append(f"「{school}」暂未提供公开政策链接")

    direction_relevance = {
        "source": str(direction_result.get("source") or "rule"),
        "level": direction_result.get("level") or "none",
        "label": direction_result.get("label") or "无关",
        "fit_level": direction_result.get("fit_level") or "none",
        "target_level": direction_result.get("target_level") or "none",
        "user_alignment": direction_result.get("user_alignment") or user_alignment,
        "user_alignment_missing": bool(direction_result.get("user_alignment_missing")),
        "matched_interest": direction_result.get("matched_interest"),
        "evidence_terms": list(direction_result.get("evidence_terms") or []),
        "evidence_sources": list(direction_result.get("evidence_sources") or []),
        "reason": direction_result.get("reason") or "",
        "per_interest": list(direction_result.get("per_interest") or []),
        "target_info_missing": target_info_missing,
    }
    return {
        "differentiation": {
            "data_status": data_status,
            "missing_fields": missing_fields,
            "matched_interests": matched_interests,
            "weak_related_interests": weak_related,
            "unmatched_interests": unmatched_interests,
            "direction_info_missing": target_info_missing,
            "direction_relevance": direction_relevance,
            "matched_colleges": matched_college_objects,
            "school_highlights": school_highlights,
            "school_specific_advantages": school_specific_advantages,
            "school_specific_gaps": school_specific_gaps,
            "profile_related_gaps": list(profile_gaps),
            "field_status": {
                "application_conditions": "provided" if has_conditions else "missing",
                "materials": "provided" if has_materials else "missing",
                "college_notes": "provided" if has_notes else "missing",
                "policy_url": "provided" if has_policy_url else "missing",
            },
            "fit_level": direction_result.get("fit_level") or "none",
        },
        "application_conditions": application_conditions,
        "materials_needed": materials,
        "areas": _dedupe_strings(all_areas + all_majors)[:120],
        "matched_college_names": _dedupe_strings(matched_college_names)[:12],
    }


BALANCE_GROUPS: list[str] = ["reach", "match", "safe_or_expand"]
BALANCE_REASON = (
    "为保持冲刺/匹配/拓展三组数量均衡，结合方向重合度与个人条件作定性梯度调整（非录取概率）。"
)


def balanced_quotas(count: int) -> dict[str, int]:
    """按候选总数计算冲刺/匹配/拓展目标配额（确定性、差不超过 1）。

    N=0→0/0/0；N=1→0/1/0（单条归匹配）；N=2→1/1/0；N≥3 时三组至少 1 条且最大最小差 ≤1。
    """

    n = max(0, int(count))
    if n == 0:
        return {"reach": 0, "match": 0, "safe_or_expand": 0}
    if n == 1:
        return {"reach": 0, "match": 1, "safe_or_expand": 0}
    if n == 2:
        return {"reach": 1, "match": 1, "safe_or_expand": 0}
    base, remainder = divmod(n, 3)
    quotas = {"reach": base, "match": base, "safe_or_expand": base}
    for group in BALANCE_GROUPS[:remainder]:
        quotas[group] += 1
    return quotas


def _mark_balanced(record: dict[str, Any], original_group: str) -> None:
    item = record["item"]
    differentiation = item.setdefault("differentiation", {})
    differentiation["balance_adjusted"] = True
    differentiation["original_group"] = original_group
    reason = str(item.get("reason") or "")
    if BALANCE_REASON not in reason:
        item["reason"] = (reason.rstrip() + " " + BALANCE_REASON).strip()


def _rebalance_records(records: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], bool]:
    """按目标配额确定性再平衡三组（保留旧工具函数契约，定位流程不调用）。"""

    total = len(records)
    quotas = balanced_quotas(total)
    counts = {group: 0 for group in BALANCE_GROUPS}
    for record in records:
        counts[record["group"]] += 1
    fallback = False
    if total >= 2:
        guard = 0
        while any(counts[group] != quotas[group] for group in BALANCE_GROUPS) and guard < total * 4 + 10:
            guard += 1
            deficit_group = next((g for g in BALANCE_GROUPS if counts[g] < quotas[g]), None)
            if deficit_group is None:
                break
            donor_group = next(
                (g for g in BALANCE_GROUPS if counts[g] > quotas[g]),
                None,
            )
            if donor_group is None:
                break
            candidates = [record for record in records if record["group"] == donor_group]
            if not candidates:
                break

            def _donor_key(record: dict[str, Any]) -> tuple[Any, ...]:
                is_preferred = bool(record.get("is_preferred"))
                fit = int(record.get("fit") or 0)
                order = int(record.get("order") or 0)
                if donor_group == "safe_or_expand":
                    return (-fit, is_preferred, order)
                if donor_group == "match":
                    target_fit = -fit if deficit_group == "reach" else fit
                    return (is_preferred, target_fit, order)
                return (is_preferred, fit, order)

            chosen = sorted(candidates, key=_donor_key)[0]
            chosen["group"] = deficit_group
            counts[donor_group] -= 1
            counts[deficit_group] += 1
            _mark_balanced(chosen, donor_group)

        if total >= 3 and any(counts[group] == 0 for group in BALANCE_GROUPS):
            fallback = True
            ordered = sorted(records, key=lambda rec: (-int(rec.get("fit") or 0), int(rec.get("order") or 0)))
            for index, record in enumerate(ordered):
                previous = record["group"]
                new_group = BALANCE_GROUPS[index % 3]
                if previous != new_group:
                    record["group"] = new_group
                    _mark_balanced(record, previous)

    grouped = {group: [] for group in BALANCE_GROUPS}
    for record in records:
        grouped[record["group"]].append(record["item"])
    return grouped, fallback


def _background_level_label(score: int) -> str:
    """兼容旧单测的文案映射：按新背景档位输出旧字段风格。"""

    if score >= 85:
        return positioning_basis.legacy_background_level_label("strong")
    if score >= 75:
        return positioning_basis.legacy_background_level_label("good")
    if score >= 60:
        return positioning_basis.legacy_background_level_label("medium")
    return positioning_basis.legacy_background_level_label("weak")


def _positioning_reason(
    *,
    school: str,
    group: str,
    band_label: str,
    readiness_label: str,
    fit_level: str,
    matched_interests: list[str],
    matched_colleges: list[str],
    is_preferred: bool,
    college: str | None = None,
    policy_note: str | None = None,
    com_note: str | None = None,
    direction_label: str = "",
    dimension_text: str = "",
    trace_note: str = "",
) -> str:
    """生成定性定位说明：明确学院、方向相关度、背景档位、政策依据、com 与合成原因，不输出概率/百分比。"""

    direction = (
        f"方向{direction_label or '命中'}：{'、'.join(matched_interests[:4])}"
        if matched_interests
        else f"方向{direction_label or '未直接命中'}"
    )
    college_text = f"；匹配学院/方向：{'、'.join(matched_colleges[:5])}" if matched_colleges else ""
    unit_label = f"「{school} · {college}」" if college else f"「{school}」（暂未收录学院列表，仅到学校级）"
    basis_parts = [f"{unit_label} 院校层次：{band_label}", readiness_label]
    if direction:
        basis_parts.append(direction)
    if dimension_text:
        basis_parts.append(f"背景维度：{dimension_text}")
    basis = "；".join(basis_parts) + college_text
    if policy_note:
        basis += f"；政策对照：{policy_note}"
    if com_note:
        basis += f"；com 参考：{com_note}"
    if trace_note:
        basis += f"；判定依据：{trace_note}"
    pref_note = "。你填写了该校为意向院校，但分组仍按方向与背景计算，不因意向直接归为匹配" if is_preferred else ""
    if group == "reach":
        reason = f"冲刺院校：{basis}。方向相关度或院校梯度偏高，可作为冲刺尝试{pref_note}。"
    elif group == "match":
        reason = f"匹配院校：{basis}。方向相关度与院校层次同当前背景较为契合，可作为重点申请{pref_note}。"
    elif fit_level == "none" and matched_interests == []:
        reason = f"拓展/待核对院校：{basis}。建议打开该校来源页面核对具体学院、导师方向和当年申请条件{pref_note}。"
    else:
        reason = f"拓展院校：{basis}。当前背景相对该校层次更充足或方向相关度较弱，可作为稳妥/拓展选择{pref_note}。"
    return reason


def _unit_units_for_school(
    *,
    wrapped: dict[str, Any],
    school: str,
    candidate_index: int,
    seen_units: set[str],
) -> list[dict[str, Any]]:
    """把学校展开为「学校+学院」定位单元；无学院列表时保留学校级兜底单元（不编造学院名）。"""

    data = wrapped.get("data") or {}
    school_key = _normalize(base_school_name(school))
    colleges = [c for c in (data.get("colleges") or []) if isinstance(c, dict) and str(c.get("college") or "").strip()]
    units: list[dict[str, Any]] = []
    for college in colleges:
        college_name = str(college.get("college") or "").strip()
        unit_key = f"{school_key}|{_normalize(college_name)}"
        if unit_key in seen_units:
            continue
        seen_units.add(unit_key)
        units.append(
            {
                "school": school,
                "college": college_name,
                "unit_key": unit_key,
                "unit_level": "college",
                "college_data": college,
                "data": {**data, "colleges": [college]},
                "wrapped": {**wrapped, "title": school, "data": {**data, "colleges": [college]}},
                "candidate_index": candidate_index,
            }
        )
    if not units:
        unit_key = f"{school_key}|__school_fallback__"
        if unit_key not in seen_units:
            seen_units.add(unit_key)
            units.append(
                {
                    "school": school,
                    "college": None,
                    "unit_key": unit_key,
                    "unit_level": "school_fallback",
                    "college_data": None,
                    "data": data,
                    "wrapped": {**wrapped, "title": school, "data": data},
                    "candidate_index": candidate_index,
                }
            )
    return units


def _select_eval_policies(
    verification: dict[str, Any],
    *,
    target_school: str,
    undergrad_school: str | None,
) -> list[dict[str, Any]]:
    """选择用于条件对照的政策：校外院校优先接收推免通知（acceptance），本校保留推荐细则。"""

    policies = list(verification.get("policies") or [])
    if not policies:
        return []
    same_school = _normalize(base_school_name(target_school)) == _normalize(base_school_name(undergrad_school or ""))
    if same_school:
        return policies

    def kind_of(entry: dict[str, Any]) -> str:
        return str((entry.get("data") or {}).get("notice_kind") or "").strip().lower()

    acceptance = [entry for entry in policies if kind_of(entry) == "acceptance"]
    if acceptance:
        return acceptance
    general = [entry for entry in policies if kind_of(entry) != "recommendation"]
    return general or policies


def _policy_note_for(policy_match: dict[str, Any], verification: dict[str, Any]) -> str | None:
    status = policy_match.get("status")
    has_policy = policy_match.get("has_policy")
    if has_policy and status == "satisfied":
        return "满足学院当年/去年政策可核对条件"
    if has_policy and status == "partial":
        return "部分条件满足，其余待核对"
    if has_policy and status == "unmet":
        return "未满足学院政策明确门槛"
    if verification.get("verification_status") == "online_verified":
        return "已官网核验政策条文，需逐条核对"
    if verification.get("verification_status") == "queued":
        return str(verification.get("gap_note") or "本次定位未排上官网核验，仅为待核对缺口")
    if verification.get("gap_note"):
        return str(verification["gap_note"])
    return None


def _policy_source_for(verification: dict[str, Any], policy_match: dict[str, Any]) -> str:
    """返回依据来源枚举（供 basis_sources.policy 与前端徽标展示）。"""

    v_status = str(verification.get("verification_status") or "")
    if verification.get("cached"):
        return "policy_cache"
    if v_status == "local":
        return "local_policy"
    if v_status == "online_verified":
        return "online_policy"
    if v_status == "queued":
        return "policy_queued"
    if policy_match.get("has_policy"):
        return "local_policy"
    return "policy_gap"


def _synthesize_group(
    *,
    interests: list[str],
    difficulty: int,
    competence: dict[str, Any],
    background_score: int | None,
    com_adjustment: int,
    direction_result: dict[str, Any],
    com_analysis: dict[str, Any],
    policy_match: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 硬门槛→基础梯度→方向/com 有界修正 合成最终组与可回查 rule_trace。"""

    required = SCHOOL_REQUIRED_SCORES.get(difficulty, 52)
    trace: list[str] = []
    coverage = str(competence.get("evidence_coverage") or "insufficient")
    effective: int | None
    gap: int | None
    if coverage == "sufficient" and background_score is not None:
        effective = max(0, min(100, int(background_score) + int(com_adjustment)))
        gap = effective - required
        if gap <= -4:
            base_group = "reach"
        elif gap < 10:
            base_group = "match"
        else:
            base_group = "safe_or_expand"
        trace.append(f"背景参考差 {gap:+d} 落入{'冲刺' if base_group == 'reach' else '匹配' if base_group == 'match' else '拓展'}区间")
    else:
        effective = None
        gap = None
        base_group = "reach" if difficulty >= 3 else "safe_or_expand"
        trace.append("背景信息不足，未据此判定为匹配")

    final_group = base_group
    boundary_upgrade = False
    direction_level = str(direction_result.get("level") or "none")
    user_alignment = str(direction_result.get("user_alignment") or "unknown")
    com_fit = str(com_analysis.get("com_fit") or "unknown")
    if interests:
        if direction_level in {"none", "weak"} and final_group == "match":
            final_group = "reach"
            trace.append("方向相关度较弱，基础匹配降为冲刺")
        elif direction_level == "medium" and difficulty >= 4 and final_group == "match":
            final_group = "reach"
            trace.append("方向中等相关且院校层次较高，基础匹配降为冲刺")
        elif (
            direction_level == "strong"
            and user_alignment in {"good", "strong"}
            and base_group == "reach"
            and gap is not None
            and -6 <= gap <= -4
            and com_fit != "low"
        ):
            final_group = "match"
            boundary_upgrade = True
            trace.append("方向强相关且个人匹配较好，紧邻边界上调为匹配")
        elif direction_level == "strong" and final_group == "match":
            trace.append("方向强相关保持匹配")
    if com_adjustment == 4:
        trace.append("com 匹配正向参考 +4")
    elif com_adjustment == 2:
        trace.append("com 匹配中度参考 +2")
    elif com_adjustment == -2:
        trace.append("com 匹配偏低参考 -2")
    elif com_adjustment == 0:
        trace.append("com 未做调整")
    if policy_match is not None:
        if not policy_match.get("has_policy"):
            trace.append("暂无可用政策条文，按中性缺口继续分组")
        elif policy_match.get("status") == "unmet":
            trace.append("政策条文明确门槛未满足")
        elif policy_match.get("status") in {"satisfied", "partial"}:
            trace.append("政策可核对条件满足/部分满足，未发现硬性不满足")
        else:
            trace.append("政策条文待核对，未发现硬性不满足")
    group_label_map = {"reach": "冲刺", "match": "匹配", "safe_or_expand": "拓展"}
    trace.append(f"最终归入{group_label_map[final_group]}")
    return {
        "base_group": base_group,
        "final_group": final_group,
        "required_score": required,
        "effective_score": effective,
        "gap": gap,
        "boundary_upgrade": boundary_upgrade,
        "rule_trace": trace,
    }


def _apply_llm_direction(
    rule_direction: dict[str, Any],
    decision: dict[str, Any] | None,
    interests: list[str],
) -> dict[str, Any]:
    """把校验通过的模型方向结论合入规则结果；未通过时保持规则结果。"""

    result = dict(rule_direction)
    result.setdefault("source", "rule")
    if not decision:
        return result
    level = str(decision.get("level") or result.get("level") or "none")
    result["level"] = level
    result["label"] = positioning_direction.LEVEL_LABELS.get(level, "无关")
    result["fit_level"] = positioning_direction.FIT_LEVEL_FOR_DIRECTION.get(level, "none")
    result["source"] = "llm_validated"
    result["reason"] = str(decision.get("reason") or result.get("reason") or "")
    matched_interest = decision.get("matched_interest")
    if level in {"strong", "medium"}:
        result["matched_interest"] = matched_interest
    else:
        result["matched_interest"] = None
    evidence_terms = list(decision.get("evidence_terms") or [])
    if evidence_terms:
        result["evidence_terms"] = evidence_terms
    per_interest = [dict(item) for item in (result.get("per_interest") or [])]
    updated = False
    for item in per_interest:
        item_interest = str(item.get("interest") or "")
        if matched_interest and item_interest == matched_interest:
            item["level"] = level
            item["source"] = "llm_validated"
            updated = True
            break
        if not matched_interest and item_interest in interests and not updated:
            item["level"] = level
            item["source"] = "llm_validated"
            updated = True
    if not updated and per_interest:
        per_interest[0]["level"] = level
        per_interest[0]["source"] = "llm_validated"
    result["per_interest"] = per_interest
    matched = [item["interest"] for item in per_interest if item.get("level") in {"strong", "medium"}]
    weak = [item["interest"] for item in per_interest if item.get("level") == "weak"]
    unmatched = [item["interest"] for item in per_interest if item.get("level") == "none"]
    if level in {"strong", "medium"} and matched_interest and matched_interest not in matched:
        matched.insert(0, matched_interest)
    result["matched_interests"] = list(dict.fromkeys(matched))
    result["weak_related_interests"] = list(dict.fromkeys(weak))
    result["unmatched_interests"] = list(dict.fromkeys(unmatched))
    return result


def _filter_soft_decisions_for_unit(
    decisions: list[dict[str, Any]], policy_match: dict[str, Any]
) -> list[dict[str, Any]]:
    """筛出适用于该单元 unknown_points 的模型软条款决定。"""

    if not decisions:
        return []
    unknown_points = list(policy_match.get("unknown_points") or [])
    if not unknown_points:
        return []
    matched: list[dict[str, Any]] = []
    for decision in decisions:
        policy_id = decision.get("policy_id")
        article_no = decision.get("article_no")
        quote_norm = positioning_direction.normalize_for_grounding(decision.get("evidence_quote"))
        if len(quote_norm) < 4:
            continue
        for point in unknown_points:
            if policy_id is not None and point.get("policy_id") != policy_id:
                continue
            if article_no is not None and (point.get("article_no") or None) != (article_no or None):
                continue
            evidence_norm = positioning_direction.normalize_for_grounding(point.get("evidence"))
            if quote_norm in evidence_norm or evidence_norm in quote_norm:
                matched.append(decision)
                break
    return matched


async def position_schools(
    db: Session,
    user_id: str,
    *,
    target_region: list[str] | None = None,
    research_interests: list[str] | None = None,
    preferred_schools: list[str] | None = None,
    limit: int = 6,
) -> dict[str, Any]:
    """院校定位服务（「学校+学院」定位单元、定性分组，不输出录取概率）。"""

    started_at = time.monotonic()
    settings = get_effective_settings()
    current_year = int(settings.resolved_current_year)
    window_years = [current_year, current_year - 1]
    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    profile = progress_service.attach_resume_to_profile(db, user_id, profile)
    completeness, _missing_fields = completeness_from_dict(profile)
    competence = positioning_basis.build_background_competence(profile, completeness=completeness)
    background_score = competence.get("score")
    major_fit_band = positioning_basis.major_fit_band(competence)
    major_fit_evidence = positioning_basis.major_fit_evidence(competence)
    strengths = positioning_basis.com_strengths(competence)
    readiness_label = positioning_basis.legacy_background_level_label(str(competence.get("band") or "unknown"))
    dimension_text = "、".join(
        f"{positioning_basis.DIMENSION_LABELS[key]}{label}"
        for key, label in positioning_basis.dimension_labels(competence).items()
    )

    interests = [str(i).strip() for i in (research_interests or (profile or {}).get("interests") or []) if str(i).strip()]
    regions = [str(r).strip() for r in (target_region or (profile or {}).get("target_regions") or []) if str(r).strip()]
    preferred = [str(s).strip() for s in (preferred_schools or (profile or {}).get("target_schools") or []) if str(s).strip()]
    loader = get_loader()
    mentor_index = _mentor_college_index(loader)
    com_records = college_com_service.load_department_com_records()

    raw_candidates = search_universities(
        q="",
        interests=[],
        preferred_schools=preferred,
        limit=500,
        loader=loader,
    )
    candidate_schools: list[tuple[dict[str, Any], float, str]] = []
    seen_schools: set[str] = set()
    for wrapped, score in raw_candidates:
        data = dict(wrapped.get("data") or {})
        school = str(data.get("school") or wrapped.get("title") or "").strip()
        key = _normalize(base_school_name(school))
        if not school or not key or key in seen_schools:
            continue
        seen_schools.add(key)
        enriched_data = _enrich_school_data(data, school, mentor_index)
        candidate_schools.append(({**wrapped, "title": school, "data": enriched_data}, float(score or 0), school))

    preferred_norm = [_normalize(p) for p in preferred if _normalize(p)]
    region_norm = [_normalize(r) for r in regions if _normalize(r)]
    profile_factors = positioning_basis.build_profile_factors(profile, competence, interests=interests)
    profile_gaps = list(profile_factors["gaps"])
    undergrad_school = (profile or {}).get("undergrad_school")

    # 第一阶段：展开定位单元并计算规则方向、背景、com 与本地政策（全部离线）。
    pre_units: list[dict[str, Any]] = []
    seen_units: set[str] = set()
    for candidate_index, (wrapped, _base_score, school) in enumerate(candidate_schools):
        units = _unit_units_for_school(
            wrapped=wrapped,
            school=school,
            candidate_index=candidate_index,
            seen_units=seen_units,
        )
        for unit in units:
            data = unit["data"]
            school_name = unit["school"]
            college = unit["college"]
            school_norm = _normalize(school_name)
            is_preferred = any(p and (p in school_norm or school_norm in p) for p in preferred_norm)
            in_region = any(r and r in _normalize(str(data.get("region") or "")) for r in region_norm)
            fields = _direction_fields_for_college(unit.get("college_data"))
            direction_result = positioning_direction.evaluate_direction_relevance(
                interests,
                fields,
                user_alignment=major_fit_band,
                user_alignment_evidence=major_fit_evidence,
            )
            difficulty = _school_difficulty(school_name, data)
            band_label = SCHOOL_LEVEL_LABELS.get(difficulty, "其他院校")
            com = college_com_service.resolve_college_com(
                school_name,
                college,
                data,
                com_records=com_records,
            )
            com_analysis = college_com_service.analyze_com_match(com, profile, strengths=strengths)
            local = retrieve_college_policies(school=school_name, college=college, target_year=current_year, loader=loader)
            pre_units.append(
                {
                    **unit,
                    "is_preferred": is_preferred,
                    "in_region": in_region,
                    "direction": direction_result,
                    "difficulty": difficulty,
                    "band_label": band_label,
                    "com_analysis": com_analysis,
                    "local_policy": local,
                    "verification": None,
                }
            )

    # 第二阶段：已配置大模型时对弱/中相关或兴趣冲突单元做一次批量方向复核（最多 20 个）。
    llm_configured = bool(settings.llm_configured)
    direction_llm_meta: dict[str, Any] = {
        "configured": llm_configured,
        "used": False,
        "provider": settings.llm_provider if llm_configured else None,
        "model": settings.llm_model if llm_configured and settings.llm_model else None,
        "prompt_version": positioning_llm_decision.PROMPT_VERSION,
        "fallback_reason": None if llm_configured else "not_configured",
        "cache_hits": 0,
        "validated_units": 0,
        "rejected_units": 0,
        "latency_ms": None,
    }
    if llm_configured and interests:
        eligible_direction_units: list[dict[str, Any]] = []
        for unit in pre_units:
            direction_result = unit["direction"]
            per_levels = {
                str(item.get("level") or "none")
                for item in (direction_result.get("per_interest") or [])
            }
            conflict = len(interests) > 1 and len(per_levels) > 1
            if direction_result.get("level") in {"weak", "medium"} or conflict:
                eligible_direction_units.append(unit)
        eligible_direction_units.sort(
            key=lambda item: (
                not item["is_preferred"],
                -positioning_direction.LEVEL_ORDER.get(str(item["direction"].get("level") or "none"), 0),
                item["candidate_index"],
                item["unit_key"],
            )
        )
        eligible_direction_units = eligible_direction_units[: positioning_llm_decision.MAX_LLM_DECISION_UNITS]
        if eligible_direction_units:
            decision_payload_units = []
            for unit in eligible_direction_units:
                college_data = unit.get("college_data") or {}
                fields = _direction_fields_for_college(college_data)
                decision_payload_units.append(
                    {
                        "unit_id": unit["unit_key"],
                        "school": unit["school"],
                        "college": unit.get("college"),
                        "majors": fields["majors"],
                        "research_areas": fields["research_areas"],
                        "mentor_areas": fields["mentor_areas"],
                        "rule_level": unit["direction"].get("level") or "none",
                    }
                )
            direction_result_llm = await positioning_llm_decision.decide_directions(
                interests=interests,
                user_alignment=major_fit_band,
                user_alignment_evidence=major_fit_evidence,
                units=decision_payload_units,
                settings=settings,
            )
            direction_llm_meta = {**direction_result_llm}
            decisions = direction_result_llm.get("decisions") or {}
            for unit in pre_units:
                decision = decisions.get(unit["unit_key"])
                if decision:
                    unit["direction"] = _apply_llm_direction(unit["direction"], decision, interests)

    # 第三阶段：本地政策对照、预分组与在线政策核验优先级队列。
    local_policy_started = time.monotonic()
    for unit in pre_units:
        local = unit["local_policy"]
        if local.get("status") == "matched":
            verification = verify_college_policy(
                school=unit["school"],
                college=unit["college"],
                target_year=current_year,
                university_data=unit["data"],
                loader=loader,
                settings=settings,
                use_cache=True,
            )
            unit["local_verification"] = verification
            eval_policies = _select_eval_policies(
                verification,
                target_school=unit["school"],
                undergrad_school=undergrad_school,
            )
            local_match = evaluate_policy_match(
                eval_policies,
                profile,
                policy_refs=[
                    ref
                    for ref in (verification.get("policy_refs") or [])
                    if ref.get("scope") == "college" or ref.get("verification") == "online_verified"
                ],
            )
        else:
            unit["local_verification"] = None
            local_match = evaluate_policy_match([], profile)
        unit["pre_policy_match"] = local_match
        if local_match.get("status") == "unmet":
            unit["pre_group"] = "excluded"
            unit["pre_synthesis"] = None
        else:
            unit["pre_synthesis"] = _synthesize_group(
                interests=interests,
                difficulty=unit["difficulty"],
                competence=competence,
                background_score=background_score,
                com_adjustment=int(unit["com_analysis"]["com_adjustment"]),
                direction_result=unit["direction"],
                com_analysis=unit["com_analysis"],
                policy_match=local_match,
            )
            unit["pre_group"] = unit["pre_synthesis"]["final_group"]
    local_policy_elapsed_ms = max(0, int((time.monotonic() - local_policy_started) * 1000))

    online_started = time.monotonic()
    total_budget = float(getattr(settings, "policy_verify_total_budget_seconds", DEFAULT_ONLINE_POLICY_TOTAL_BUDGET_SECONDS) or DEFAULT_ONLINE_POLICY_TOTAL_BUDGET_SECONDS)
    max_online_colleges = int(getattr(settings, "policy_verify_max_online_colleges", DEFAULT_MAX_ONLINE_POLICY_VERIFICATIONS) or DEFAULT_MAX_ONLINE_POLICY_VERIFICATIONS)
    college_budget = float(getattr(settings, "policy_verify_college_budget_seconds", DEFAULT_ONLINE_POLICY_COLLEGE_BUDGET_SECONDS) or DEFAULT_ONLINE_POLICY_COLLEGE_BUDGET_SECONDS)
    online_enabled = bool(getattr(settings, "policy_verify_online_enabled", True))

    queue_candidates: list[dict[str, Any]] = []
    for unit in pre_units:
        local = unit["local_policy"]
        if local.get("status") == "matched":
            unit["queue_entry"] = {
                "tier": 0,
                "rank": None,
                "kind": "local_matched",
                "entry_urls": [],
            }
            continue
        entry_urls = (
            policy_entry_urls(unit["school"], unit["college"], unit["data"], settings)
            if unit["college"]
            else []
        )
        unit["entry_urls"] = entry_urls
        cached = (
            get_cached_policy_verification(
                school=unit["school"],
                college=unit["college"],
                target_year=current_year,
                university_data=unit["data"],
                settings=settings,
                entry_urls=entry_urls,
            )
            if entry_urls
            else None
        )
        if cached is not None:
            unit["queue_entry"] = {
                "tier": 0,
                "kind": "cache_hit",
                "entry_urls": entry_urls,
                "cached_result": cached,
            }
            queue_candidates.append(unit)
            continue
        fit_rank = positioning_direction.LEVEL_ORDER.get(str(unit["direction"].get("level") or "none"), 0)
        pre_gap = (unit.get("pre_synthesis") or {}).get("gap")
        local_status = str(local.get("status") or "")
        if not unit["college"] or not entry_urls:
            tier = 4
        elif (
            unit.get("pre_group") == "match"
            or (unit.get("pre_group") == "reach" and pre_gap is not None and abs(int(pre_gap)) <= 10)
            or (unit["is_preferred"] and fit_rank >= 2)
            or local_status in {"out_of_window", "school_only"}
        ):
            tier = 1
        elif fit_rank >= 2:
            tier = 2
        else:
            tier = 3
        unit["queue_entry"] = {"tier": tier, "kind": "online", "entry_urls": entry_urls}
        queue_candidates.append(unit)

    queue_candidates.sort(
        key=lambda item: (
            int(item["queue_entry"]["tier"]),
            not item["is_preferred"],
            item["in_region"] is False if region_norm else False,
            -positioning_direction.LEVEL_ORDER.get(str(item["direction"].get("level") or "none"), 0),
            abs(int((item.get("pre_synthesis") or {}).get("gap")))
            if (item.get("pre_synthesis") or {}).get("gap") is not None
            else 10**6,
            item["candidate_index"],
            item["unit_key"],
        )
    )
    for rank, unit in enumerate(queue_candidates):
        unit["queue_entry"]["rank"] = rank

    deadline = online_started + total_budget
    online_attempted = 0
    online_verified = 0
    deferred_cap = 0
    deferred_budget = 0
    skipped_disabled = 0
    no_entry_count = 0
    cache_hits = 0
    local_matched_count = 0
    budget_allocated_total = 0.0
    queue_meta: dict[str, Any] = {}

    # 按队列优先级（queue_rank）依次消耗在线名额：rank 越小越先核验；
    # 本地已匹配单元无 rank，不占在线名额，放在最后处理即可。
    ordered_units = sorted(
        pre_units,
        key=lambda item: (
            item["queue_entry"].get("rank") is None,
            item["queue_entry"].get("rank")
            if item["queue_entry"].get("rank") is not None
            else 0,
            item["candidate_index"],
            item["unit_key"],
        ),
    )
    for unit in ordered_units:
        queue_entry = unit["queue_entry"]
        kind = queue_entry["kind"]
        tier = int(queue_entry["tier"])
        rank = queue_entry.get("rank")
        allocated_budget: float | None = None
        coverage_note = ""
        if kind == "local_matched":
            local_matched_count += 1
            verification = dict(unit["local_verification"] or {})
            verification["queue_status"] = "local_matched"
            coverage_note = "已引用本地学院当年/去年政策（未联网）"
        elif kind == "cache_hit":
            cache_hits += 1
            verification = dict(queue_entry.get("cached_result") or {})
            verification["cached"] = True
            verification["queue_status"] = "cache_hit"
            coverage_note = "复用进程内缓存核验结果（不占在线名额与预算）"
        elif tier == 4:
            no_entry_count += 1
            entry_urls = queue_entry.get("entry_urls") or []
            if not unit["college"]:
                offline_settings = settings.model_copy(update={"policy_verify_online_enabled": False})
                verification = verify_college_policy(
                    school=unit["school"],
                    college=unit["college"],
                    target_year=current_year,
                    university_data=unit["data"],
                    loader=loader,
                    settings=offline_settings,
                    use_cache=False,
                )
            elif entry_urls:
                verification = verify_college_policy(
                    school=unit["school"],
                    college=unit["college"],
                    target_year=current_year,
                    university_data=unit["data"],
                    loader=loader,
                    settings=settings,
                    use_cache=True,
                )
            else:
                enabled_settings = settings.model_copy(
                    update={"policy_verify_online_enabled": True, "policy_verify_cache_ttl_hours": 1}
                )
                verification = verify_college_policy(
                    school=unit["school"],
                    college=unit["college"],
                    target_year=current_year,
                    university_data=unit["data"],
                    loader=loader,
                    settings=enabled_settings,
                    use_cache=False,
                )
            verification["queue_status"] = "no_entry"
            coverage_note = "无可用官方入口，未发起在线核验"
        elif not online_enabled:
            skipped_disabled += 1
            offline_settings = settings.model_copy(update={"policy_verify_online_enabled": False})
            verification = verify_college_policy(
                school=unit["school"],
                college=unit["college"],
                target_year=current_year,
                university_data=unit["data"],
                loader=loader,
                settings=offline_settings,
                use_cache=False,
            )
            verification["queue_status"] = "skipped_disabled"
            coverage_note = "在线核验未开启，保留本地检索缺口"
        elif online_attempted >= max_online_colleges:
            deferred_cap += 1
            verification = queued_verification_result(
                school=unit["school"],
                college=unit["college"],
                target_year=current_year,
                local=unit["local_policy"],
                queue_status="deferred_cap",
                entry_urls=queue_entry.get("entry_urls") or [],
            )
            coverage_note = "达到本次在线核验学院数上限，暂未核验（中性缺口，不作为负面判断）"
        elif time.monotonic() >= deadline:
            deferred_budget += 1
            verification = queued_verification_result(
                school=unit["school"],
                college=unit["college"],
                target_year=current_year,
                local=unit["local_policy"],
                queue_status="deferred_budget",
                entry_urls=queue_entry.get("entry_urls") or [],
            )
            coverage_note = "本次在线核验总预算已用尽，暂未核验（中性缺口，不作为负面判断）"
        else:
            remaining_total = deadline - time.monotonic()
            allocate = min(college_budget, remaining_total)
            if allocate <= 0:
                deferred_budget += 1
                verification = queued_verification_result(
                    school=unit["school"],
                    college=unit["college"],
                    target_year=current_year,
                    local=unit["local_policy"],
                    queue_status="deferred_budget",
                    entry_urls=queue_entry.get("entry_urls") or [],
                )
                coverage_note = "本次在线核验总预算已用尽，暂未核验（中性缺口，不作为负面判断）"
            else:
                allocated_budget = round(allocate, 3)
                budget_allocated_total += allocated_budget
                verification = verify_college_policy(
                    school=unit["school"],
                    college=unit["college"],
                    target_year=current_year,
                    university_data=unit["data"],
                    loader=loader,
                    settings=settings,
                    use_cache=True,
                    budget_seconds=allocate,
                )
                if verification.get("cached"):
                    cache_hits += 1
                    verification = {**verification, "queue_status": "cache_hit"}
                    coverage_note = "复用进程内缓存核验结果（不占在线名额与预算）"
                else:
                    online_attempted += 1
                    if verification.get("verification_status") == "online_verified":
                        online_verified += 1
                        verification = {**verification, "queue_status": "online_verified"}
                        coverage_note = "已在预算内完成官网核验"
                    else:
                        verification = {**verification, "queue_status": "online_attempted_failed"}
                        coverage_note = "官网核验未取得可用政策，按中性缺口处理"
        verification = {
            **verification,
            "queue_tier": tier,
            "queue_rank": rank,
            "budget_seconds": allocated_budget,
            "coverage_note": coverage_note or verification.get("coverage_note"),
        }
        unit["verification"] = verification

    online_elapsed_ms = max(0, int((time.monotonic() - online_started) * 1000))
    budget_seconds_used = round(min(total_budget, max(0.0, time.monotonic() - online_started)), 3)
    queue_meta = {
        "total_units": len(pre_units),
        "local_matched": local_matched_count,
        "cache_hits": cache_hits,
        "online_attempted": online_attempted,
        "online_verified": online_verified,
        "deferred_cap": deferred_cap,
        "deferred_budget": deferred_budget,
        "skipped_disabled": skipped_disabled,
        "no_entry": no_entry_count,
        "budget_seconds_used": budget_seconds_used,
    }

    # 第四阶段：确定性政策对照 + 可选模型软条款核对（只影响说明/状态，不影响硬门槛排除）。
    for unit in pre_units:
        verification = unit["verification"] or {}
        eval_policies = _select_eval_policies(
            verification,
            target_school=unit["school"],
            undergrad_school=undergrad_school,
        )
        policy_match = evaluate_policy_match(
            eval_policies,
            profile,
            policy_refs=[
                ref
                for ref in (verification.get("policy_refs") or [])
                if ref.get("scope") == "college" or ref.get("verification") == "online_verified"
            ],
        )
        policy_match.setdefault("soft_points", [])
        policy_match.setdefault("soft_source", "rule")
        unit["policy_match"] = policy_match
        unit["eval_policies"] = eval_policies

    soft_llm_meta: dict[str, Any] = {
        "configured": llm_configured,
        "used": False,
        "provider": settings.llm_provider if llm_configured else None,
        "model": settings.llm_model if llm_configured and settings.llm_model else None,
        "prompt_version": positioning_llm_decision.PROMPT_VERSION,
        "fallback_reason": None if llm_configured else "not_configured",
        "cache_hits": 0,
        "validated_units": 0,
        "rejected_units": 0,
        "latency_ms": None,
    }
    unique_clauses: list[dict[str, Any]] = []
    clause_keys: dict[tuple[Any, ...], str] = {}
    unit_clause_ids: dict[str, list[str]] = {}
    if llm_configured:
        for unit in pre_units:
            policy_match = unit["policy_match"]
            if policy_match.get("status") == "unmet":
                continue
            ids: list[str] = []
            for point in policy_match.get("unknown_points") or []:
                evidence = str(point.get("evidence") or "").strip()
                if not positioning_llm_decision.is_qualitative_soft_clause(evidence):
                    continue
                key = (
                    point.get("policy_id"),
                    point.get("article_no"),
                    positioning_direction.compact_text(evidence),
                )
                clause_id = clause_keys.get(key)
                if clause_id is None:
                    clause_id = f"c{len(unique_clauses) + 1}"
                    clause_keys[key] = clause_id
                    unique_clauses.append(
                        {
                            "clause_id": clause_id,
                            "policy_id": point.get("policy_id"),
                            "article_no": point.get("article_no"),
                            "topic": point.get("topic"),
                            "text": evidence,
                        }
                    )
                if clause_id not in ids:
                    ids.append(clause_id)
            if ids:
                unit_clause_ids[unit["unit_key"]] = ids
        if unique_clauses:
            soft_profile_summary = positioning_llm_decision.build_profile_decision_summary(profile)
            soft_result = await positioning_llm_decision.decide_policy_soft(
                clauses=unique_clauses,
                profile_summary=soft_profile_summary,
                settings=settings,
            )
            soft_llm_meta = {**soft_result}
            decisions = list(soft_result.get("decisions") or [])
            for unit in pre_units:
                ids = set(unit_clause_ids.get(unit["unit_key"]) or [])
                if not ids:
                    continue
                eligible_decisions = [
                    decision
                    for decision in decisions
                    if str(decision.get("clause_id") or "") in ids
                ]
                if not eligible_decisions:
                    continue
                unit_decisions = _filter_soft_decisions_for_unit(eligible_decisions, unit["policy_match"])
                if unit_decisions:
                    unit["policy_match"] = apply_validated_soft_matches(unit["policy_match"], unit_decisions)

    # 第五阶段：最终分组合成、可解释依据、响应构造与排序。
    records: list[dict[str, Any]] = []
    differentiation_summary: list[dict[str, Any]] = []
    policy_filtered_reasons: list[dict[str, Any]] = []
    verification_stats: dict[str, int] = {}
    policy_entries_for_narrative: list[dict[str, Any]] = []

    for unit in pre_units:
        school_name = unit["school"]
        college = unit["college"]
        data = unit["data"]
        wrapped = unit["wrapped"]
        verification = unit["verification"] or {}
        policy_match = unit["policy_match"]
        v_status = str(verification.get("verification_status") or "missing")
        verification_stats[v_status] = verification_stats.get(v_status, 0) + 1
        if not policy_match.get("recommended"):
            reasons = [point.get("text") for point in policy_match.get("unmet_points") or []]
            policy_filtered_reasons.append(
                {
                    "school": school_name,
                    "college": college,
                    "reasons": reasons[:4],
                }
            )
            continue

        difficulty = unit["difficulty"]
        band_label = unit["band_label"]
        direction_result = unit["direction"]
        fit_level = str(direction_result.get("fit_level") or "none")
        direction_level = str(direction_result.get("level") or "none")
        com_analysis = unit["com_analysis"]
        com_type = str(com_analysis.get("com_type") or "unknown")
        com_fit = str(com_analysis.get("com_fit") or "unknown")
        com_adjustment = int(com_analysis.get("com_adjustment") or 0)
        synthesis = _synthesize_group(
            interests=interests,
            difficulty=difficulty,
            competence=competence,
            background_score=background_score,
            com_adjustment=com_adjustment,
            direction_result=direction_result,
            com_analysis=com_analysis,
            policy_match=policy_match,
        )
        group = synthesis["final_group"]
        required_score = synthesis["required_score"]
        effective_score = synthesis["effective_score"]
        gap = synthesis["gap"]

        diff_payload = _differentiate_school(
            school=school_name,
            data=data,
            interests=interests,
            profile_gaps=profile_gaps,
            direction_result=direction_result,
            user_alignment=major_fit_band,
            user_alignment_evidence=major_fit_evidence,
        )
        differentiation = diff_payload["differentiation"]
        matched_interests = differentiation["matched_interests"]
        matched_colleges = diff_payload["matched_college_names"]
        areas = diff_payload["areas"]
        areas_text = "、".join(areas[:20]) or "暂无公开信息"

        policy_note = _policy_note_for(policy_match, verification)
        com_note = None
        if com_type != "unknown":
            com_note = f"{com_analysis.get('com_type_label')} / 优势{com_analysis.get('user_advantage_label')} / 匹配度{com_analysis.get('com_fit_label')}"
        position_reason = _positioning_reason(
            school=school_name,
            group=group,
            band_label=band_label,
            readiness_label=readiness_label,
            fit_level=fit_level,
            matched_interests=matched_interests,
            matched_colleges=matched_colleges,
            is_preferred=unit["is_preferred"],
            college=college,
            policy_note=policy_note,
            com_note=com_note,
            direction_label=str(direction_result.get("label") or ""),
            dimension_text=dimension_text,
            trace_note="；".join(synthesis["rule_trace"][-3:]),
        )
        differentiation["school_difficulty"] = {
            "level": difficulty,
            "label": band_label,
            "required_background": required_score,
            "profile_gap": gap,
        }
        differentiation["original_group"] = group
        differentiation["balance_adjusted"] = False
        differentiation["college"] = college
        differentiation["unit_level"] = unit["unit_level"]
        differentiation["policy_match_status"] = policy_match["status"]
        differentiation["com_type"] = com_type
        differentiation["com_fit"] = com_fit

        policy_refs = list(verification.get("policy_refs") or [])
        policy_refs.extend(verification.get("school_policy_refs") or [])
        policy_entries_for_narrative.extend(verification.get("policies") or [])

        years = [wrapped.get("applicable_year")] if wrapped.get("applicable_year") is not None else []
        for ref in policy_refs:
            year = ref.get("applicable_year") or ref.get("policy_year")
            if year and year not in years:
                years.append(year)

        recommendation_status = (
            "recommended"
            if policy_match.get("has_policy") and policy_match.get("status") in {"satisfied", "partial"}
            else "pending_check"
        )
        policy_gaps: list[str] = []
        if verification.get("gap_note"):
            policy_gaps.append(str(verification["gap_note"]))
        if policy_match.get("has_policy") and policy_match.get("status") == "unknown":
            policy_gaps.append("学院政策条文暂无法结构化核对，请打开官方链接逐条核对")
        combined_gaps = list(dict.fromkeys([*differentiation["school_specific_gaps"], *policy_gaps]))
        differentiation["school_specific_gaps"] = combined_gaps

        direction_source = str(direction_result.get("source") or "rule")
        policy_source = _policy_source_for(verification, policy_match)
        soft_source = str(policy_match.get("soft_source") or "rule")
        clause_count = sum(len((entry.get("data") or {}).get("clauses") or []) for entry in unit.get("eval_policies") or [])
        background_decision = {
            "source": "rule",
            "score": background_score,
            "band": str(competence.get("band") or "unknown"),
            "level_label": str(competence.get("level_label") or "待补充"),
            "coverage": str(competence.get("evidence_coverage") or "insufficient"),
            "com_adjustment": com_adjustment,
            "effective_score": effective_score,
            "gap": gap,
            "dimensions": positioning_basis.dimension_labels(competence),
            "unknown_dimensions": list(competence.get("unknown_dimensions") or []),
            "rubric_version": str(competence.get("rubric_version") or ""),
        }
        direction_decision = {
            "source": direction_source,
            "level": direction_level,
            "label": str(direction_result.get("label") or "无关"),
            "target_level": str(direction_result.get("target_level") or "none"),
            "user_alignment": str(direction_result.get("user_alignment") or major_fit_band),
            "matched_interest": direction_result.get("matched_interest"),
            "evidence_terms": list(direction_result.get("evidence_terms") or []),
            "evidence_sources": list(direction_result.get("evidence_sources") or []),
            "reason": str(direction_result.get("reason") or ""),
            "per_interest": list(direction_result.get("per_interest") or []),
            "target_info_missing": bool(direction_result.get("target_info_missing")),
            "user_alignment_missing": bool(direction_result.get("user_alignment_missing")),
        }
        policy_decision = {
            "source": policy_source,
            "verification_status": v_status,
            "queue_status": verification.get("queue_status"),
            "queue_tier": verification.get("queue_tier"),
            "status": policy_match.get("status"),
            "has_policy": bool(policy_match.get("has_policy")),
            "clause_count": clause_count,
            "soft_source": soft_source,
            "gap_note": verification.get("gap_note"),
        }
        decision_basis = {
            "rule_version": POSITIONING_RULE_VERSION,
            "background": background_decision,
            "direction": direction_decision,
            "policy": policy_decision,
            "com": {
                "com_type": com_type,
                "advantage_type": com_analysis.get("user_advantage_type"),
                "com_fit": com_fit,
                "adjustment": com_adjustment,
                "source": "rule",
            },
            "synthesis": synthesis,
        }
        basis_sources = {
            "background": "rule",
            "direction": direction_source,
            "policy": policy_source,
            "policy_soft": soft_source,
            "group": "rule",
            "reason": "rule",
            "narrative": "fallback",
        }
        college_name = college
        item = {
            "school": school_name,
            "college": college_name,
            "unit_key": unit["unit_key"],
            "unit_level": unit["unit_level"],
            "region": data.get("region"),
            "reason": position_reason,
            "major_fit": {
                "research_interests": interests,
                "school_research_areas": areas_text,
                "colleges": [
                    c.get("college")
                    for c in (data.get("colleges") or [])
                    if isinstance(c, dict) and c.get("college")
                ][:20],
                "matched_colleges": matched_colleges,
            },
            "application_conditions": diff_payload["application_conditions"],
            "advantages": differentiation["school_specific_advantages"],
            "gaps": combined_gaps,
            "materials_needed": diff_payload["materials_needed"],
            "source_years": years,
            "credibility": wrapped.get("credibility"),
            "credibility_label": wrapped.get("credibility_label"),
            "source": wrapped.get("source"),
            "confidence_note": wrapped.get("credibility_note"),
            "differentiation": differentiation,
            "policy_refs": policy_refs,
            "policy_match": policy_match,
            "com_analysis": com_analysis,
            "policy_verification": {
                "verification_status": v_status,
                "reason_code": verification.get("reason_code"),
                "gap_note": verification.get("gap_note"),
                "source_url": verification.get("source_url"),
                "checked_at": verification.get("checked_at"),
                "target_year": current_year,
                "window_years": window_years,
                "entry_urls": verification.get("entry_urls") or [],
                "cached": bool(verification.get("cached")),
                "out_of_window_count": len(verification.get("out_of_window_refs") or []),
                "queue_status": verification.get("queue_status"),
                "queue_tier": verification.get("queue_tier"),
                "queue_rank": verification.get("queue_rank"),
                "budget_seconds": verification.get("budget_seconds"),
                "coverage_note": verification.get("coverage_note"),
            },
            "recommendation_status": recommendation_status,
            "positioning_basis": {
                "school_band": band_label,
                "background_level": readiness_label,
                "direction_fit": fit_level,
                "effective_background_score": effective_score,
                "policy_window": window_years,
                "com_type": com_type,
                "com_fit": com_fit,
                "background_band": str(competence.get("band") or "unknown"),
                "background_level_label": str(competence.get("level_label") or "待补充"),
                "direction_relevance_label": str(direction_result.get("label") or "无关"),
                "basis_source": "llm_validated" if (direction_source == "llm_validated" or soft_source == "llm_validated") else "rule",
            },
            "decision_basis": decision_basis,
            "basis_sources": basis_sources,
        }
        records.append(
            {
                "item": item,
                "wrapped": wrapped,
                "group": group,
                "fit": positioning_direction.LEVEL_ORDER.get(direction_level, 0),
                "fit_level": fit_level,
                "difficulty": difficulty,
                "gap": gap,
                "is_preferred": unit["is_preferred"],
                "in_region": unit["in_region"],
                "order": (unit["candidate_index"], unit["unit_key"]),
                "policy_status": policy_match.get("status"),
                "policy_has": bool(policy_match.get("has_policy")),
                "com_fit": com_fit,
            }
        )
        differentiation_summary.append(
            {
                "school": school_name,
                "college": college_name,
                "unit_key": unit["unit_key"],
                "data_status": differentiation["data_status"],
                "missing_fields": differentiation["missing_fields"],
                "matched_interests": matched_interests,
                "direction_level": direction_level,
                "group": group,
                "policy_match": policy_match.get("status"),
                "queue_status": verification.get("queue_status"),
                "com_type": com_type,
            }
        )

    fit_rank = {"high": 3, "medium": 2, "low": 1, "none": 0}
    com_rank = {"high": 0, "medium": 1, "unknown": 2, "low": 3}

    def _policy_sort_rank(record: dict[str, Any]) -> int:
        status = str(record.get("policy_status") or "unknown")
        has_policy = bool(record.get("policy_has"))
        if has_policy and status == "satisfied":
            return 0
        if has_policy and status == "partial":
            return 1
        if has_policy:
            return 2
        return 3

    by_group: dict[str, list[dict[str, Any]]] = {g: [] for g in ("reach", "match", "safe_or_expand")}
    for record in records:
        by_group[record["group"]].append(record)
    for group_name, group_records in by_group.items():
        if group_name == "reach":
            group_records.sort(
                key=lambda rec: (
                    not rec["is_preferred"],
                    rec["in_region"] is False if region_norm else False,
                    -fit_rank.get(rec["fit_level"], 0),
                    _policy_sort_rank(rec),
                    abs(int(rec["gap"])) if rec["gap"] is not None else 10**6,
                    com_rank.get(str(rec.get("com_fit")), 3),
                    rec["order"],
                )
            )
        else:
            group_records.sort(
                key=lambda rec: (
                    not rec["is_preferred"],
                    rec["in_region"] is False if region_norm else False,
                    -fit_rank.get(rec["fit_level"], 0),
                    _policy_sort_rank(rec),
                    -int(rec["gap"]) if rec["gap"] is not None else 10**6,
                    com_rank.get(str(rec.get("com_fit")), 3),
                    rec["order"],
                )
            )

    target_count = max(1, min(20, int(limit or 6)))
    selected: list[dict[str, Any]] = []
    group_order = ["match", "reach", "safe_or_expand"]
    pointers = {group: 0 for group in group_order}
    while len(selected) < target_count and any(pointers[group] < len(by_group[group]) for group in group_order):
        progressed = False
        for group in group_order:
            index = pointers[group]
            if index < len(by_group[group]) and len(selected) < target_count:
                selected.append(by_group[group][index])
                pointers[group] += 1
                progressed = True
        if not progressed:
            break

    groups: dict[str, list[dict[str, Any]]] = {g: [] for g in ("reach", "match", "safe_or_expand")}
    for record in selected:
        groups[record["group"]].append(record["item"])
    wrapped_entries = [record["wrapped"] for record in selected]

    criteria_note = (
        f"定位结果按冲刺/匹配/拓展作定性分组，定位单元为「学校+学院」：优先结合目标方向与学院/导师公开研究方向的相关程度分级"
        f"（强/中/弱/无关）及本科专业与科研经历匹配，背景维度与背景评估规则同源（{competence.get('rubric_version')}），"
        f"参考知识库与学院官网当年或去年（{'、'.join(str(y) for y in window_years)}）推免政策条文核对可公开条件，"
        "并结合学院强/弱 com 作定性梯度判断；判定依据标注规则或模型校验来源，模型不可用或输出未通过校验时自动按规则降级；"
        "政策条文明确不满足时不推荐；缺少当年/去年政策或本次未排上核验时标注中性缺口而不臆断，不把未核验当作满足条件。"
        "不人为把三组凑成相同数量，分组不代表录取概率。"
    )
    if not interests:
        criteria_note += "补充目标研究方向可提升匹配准确性。"
    if not candidate_schools:
        criteria_note += "暂未检索到院校条目，请调整条件后重试。"
    if policy_filtered_reasons:
        criteria_note += f"本次有 {len(policy_filtered_reasons)} 个学院因不满足政策明确条件未列入推荐，可调整条件或核对官方原文。"

    group_labels = {"reach": "冲刺", "match": "匹配", "safe_or_expand": "拓展"}

    def _unit_display(item: dict[str, Any]) -> str:
        school_name = str(item.get("school") or "")
        college_name = str(item.get("college") or "").strip()
        return f"{school_name}·{college_name}" if college_name else school_name

    group_summary = "；".join(
        f"{group_labels[group]}：{'、'.join(_unit_display(item) for item in groups[group]) or '暂无'}"
        for group in ("reach", "match", "safe_or_expand")
    )
    deduped_policy_entries: list[dict[str, Any]] = []
    seen_policy_ids: set[str] = set()
    for entry in policy_entries_for_narrative:
        entry_id = str(entry.get("id") or "")
        if entry_id and entry_id not in seen_policy_ids:
            seen_policy_ids.add(entry_id)
            deduped_policy_entries.append(entry)

    combined_llm_meta = _merge_llm_meta(
        direction_llm_meta,
        soft_llm_meta,
        configured=llm_configured,
        settings=settings,
    )
    narrative_started = time.monotonic()
    result, ctx = await generate_narrative(
        mode="positioning",
        question=(
            "请根据我的背景给出冲刺、匹配和拓展院校（学校+学院粒度）定位。系统已按方向相关度分级、"
            "与背景评估同源的背景维度、当年或去年学院推免政策对照、强弱 com 匹配与判定依据合成如下分组："
            f"{group_summary}。请严格以此分组与判定依据为基准解释，标注依据来自规则还是模型校验，"
            "不要自行改变学院分组，不得编造政策条文、链接或录取概率（百分比/概率承诺）。"
        ),
        profile=profile,
        policy_entries=deduped_policy_entries[:6],
        admission_entries=wrapped_entries,
        extra_metadata={
            "research_interests": interests,
            "differentiation_summary": differentiation_summary,
            "group_counts": {g: len(groups[g]) for g in groups},
            "profile_background_level": readiness_label,
            "quota_balancing": "disabled",
            "positioning_unit": "school+college",
            "policy_window": window_years,
            "positioning_rule_version": POSITIONING_RULE_VERSION,
            "decision_engine": combined_llm_meta,
        },
        timeout_seconds=float(getattr(settings, "positioning_llm_narrative_timeout_seconds", 15.0) or 15.0),
    )
    narrative_elapsed_ms = max(0, int((time.monotonic() - narrative_started) * 1000))
    narrative_source = "llm" if (not result.degraded and result.provider != "fallback") else "fallback"
    for group_items in groups.values():
        for item in group_items:
            item.setdefault("basis_sources", {})["narrative"] = narrative_source

    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    citations = ctx["citations"] or []
    credibility_flags = flags_from_citations(citations, ["ai_suggestion"] + (["missing_info"] if not selected else []))

    response: dict[str, Any] = {
        "groups": groups,
        "profile_factors": profile_factors,
        "criteria_note": criteria_note,
        "narrative": content,
        "citations": citations,
        "credibility_flags": credibility_flags,
        "meta": meta_from_result(
            result,
            truncated_context=ctx["truncated_context"],
            credibility_adjusted=adjustments["credibility_adjusted"],
        ),
    }
    if adjustments["probability_adjusted"]:
        response["meta"]["probability_adjusted"] = True
    response["meta"]["balance_fallback"] = False
    response["meta"]["balanced_quotas"] = {g: len(groups[g]) for g in ("reach", "match", "safe_or_expand")}
    response["meta"]["group_counts"] = dict(response["meta"]["balanced_quotas"])
    response["meta"]["quota_balancing"] = "disabled"
    response["meta"]["positioning_unit"] = "school+college"
    response["meta"]["policy_window_years"] = window_years
    response["meta"]["policy_filtered_count"] = len(policy_filtered_reasons)
    response["meta"]["policy_filtered_reasons"] = policy_filtered_reasons[:10]
    response["meta"]["policy_verification_stats"] = verification_stats
    response["meta"]["units_total"] = len(pre_units)
    response["meta"]["positioning_rule_version"] = POSITIONING_RULE_VERSION
    response["meta"]["policy_queue"] = queue_meta
    response["meta"]["decision_engine"] = {
        "mode": "rule_plus_llm" if combined_llm_meta.get("used") else "rule_only",
        "llm": combined_llm_meta,
    }
    response["meta"]["timings_ms"] = {
        "total": max(0, int((time.monotonic() - started_at) * 1000)),
        "local_policy": local_policy_elapsed_ms,
        "policy_online": online_elapsed_ms,
        "llm_decision": int(
            (direction_llm_meta.get("latency_ms") or 0) + (soft_llm_meta.get("latency_ms") or 0)
        ),
        "llm_narrative": narrative_elapsed_ms,
    }
    if any(groups.values()):
        progress_service.advance_progress(db, user_id, "positioning", "pending_completion", "已生成一次院校定位结果")
    save_service_run(
        db,
        user_id,
        "positioning",
        {
            "target_region": regions,
            "research_interests": interests,
            "preferred_schools": preferred,
            "limit": target_count,
        },
        response,
    )
    return response


def _merge_llm_meta(
    direction_meta: dict[str, Any],
    soft_meta: dict[str, Any],
    *,
    configured: bool,
    settings: Any,
) -> dict[str, Any]:
    """合并方向复核与政策软条款两次模型调用元信息（不含任何密钥）。"""

    provider = direction_meta.get("provider") or soft_meta.get("provider") or (settings.llm_provider if configured else None)
    model = direction_meta.get("model") or soft_meta.get("model") or (settings.llm_model if configured and settings.llm_model else None)
    fallback_reasons = [
        meta.get("fallback_reason")
        for meta in (direction_meta, soft_meta)
        if meta.get("fallback_reason")
    ]
    if not configured:
        fallback_reason = "not_configured"
    else:
        # 若任一路径失败但另一路成功，仍保留失败原因供前端提示已降级部分
        fallback_reason = fallback_reasons[0] if fallback_reasons else None
    latencies = [meta.get("latency_ms") for meta in (direction_meta, soft_meta) if meta.get("latency_ms") is not None]
    used = bool(direction_meta.get("used") or soft_meta.get("used"))
    return {
        "configured": configured,
        "used": used,
        "provider": provider,
        "model": model,
        "prompt_version": positioning_llm_decision.PROMPT_VERSION,
        "fallback_reason": fallback_reason,
        "cache_hits": int(direction_meta.get("cache_hits") or 0) + int(soft_meta.get("cache_hits") or 0),
        "validated_units": int(direction_meta.get("validated_units") or 0) + int(soft_meta.get("validated_units") or 0),
        "rejected_units": int(direction_meta.get("rejected_units") or 0) + int(soft_meta.get("rejected_units") or 0),
        "direction_validated_units": int(direction_meta.get("validated_units") or 0),
        "soft_validated_clauses": int(soft_meta.get("validated_units") or 0),
        "latency_ms": sum(int(value) for value in latencies) if latencies else None,
    }


def candidates_schools_exist(candidate_schools: list[Any]) -> bool:
    """辅助判断候选池是否为空（保持原 criteria_note 空池提示口径）。"""

    return bool(candidate_schools)
