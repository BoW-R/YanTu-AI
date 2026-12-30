"""导师匹配服务：基于公开导师信息与学生真实经历，不虚构联系方式/论文/招生意向。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.knowledge.loader import get_loader
from app.knowledge.mentor_title import clean_mentor_title
from app.knowledge.retrievers import retrieve_admission_info, search_mentors
from app.services import mentor_import_service, progress_service
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import flags_from_citations
from app.services.narrative import generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile


def _normalize(value: str) -> str:
    """小写并去首尾空白的字符串归一化工具。"""

    return str(value or "").strip().lower()


def _mentor_subset(wrapped: dict[str, Any]) -> dict[str, Any]:
    """提取导师响应所需字段子集（与导师总表统一字段口径一致，清洗占位 Title）。"""

    data = wrapped.get("data") or {}
    title = clean_mentor_title(data.get("title"), school=data.get("school"), name=data.get("name"))
    return {
        "id": wrapped.get("id"),
        "mentor_id": wrapped.get("id"),
        "name": data.get("name"),
        "school": data.get("school"),
        "college": data.get("college"),
        "title": title,
        "research_interests": data.get("research_interests") or [],
        "lab": data.get("lab"),
        "recent_publications": data.get("recent_publications") or [],
        "public_contact": data.get("public_contact"),
        "recruitment_info": data.get("recruitment_info"),
        "profile_source": data.get("profile_source"),
        "summary": data.get("summary"),
        "direction": data.get("direction"),
        "homepage_status": data.get("homepage_status"),
        "homepage_source": data.get("homepage_source"),
        "homepage_note": data.get("homepage_note"),
        "applicable_year": wrapped.get("applicable_year"),
        "credibility": wrapped.get("credibility"),
        "credibility_label": wrapped.get("credibility_label"),
        "confidence_note": wrapped.get("credibility_note"),
        "source": wrapped.get("source"),
    }


def _profile_experience_text(profile: dict[str, Any] | None) -> str:
    """预先提取学生科研/项目经历与专业文本并归一化，供多个导师打分复用。"""

    parts: list[str] = []
    if profile:
        for item in profile.get("research_experiences") or []:
            if isinstance(item, dict):
                parts.extend([
                    str(item.get("title") or ""),
                    str(item.get("project_intro") or item.get("project_description") or item.get("intro") or ""),
                    str(item.get("contribution") or item.get("description") or ""),
                ])
            else:
                parts.append(str(item))
        for item in profile.get("projects_internships") or []:
            if isinstance(item, dict):
                parts.extend([
                    str(item.get("name") or ""),
                    str(item.get("category") or ""),
                    str(item.get("project_intro") or item.get("project_description") or item.get("description") or ""),
                    str(item.get("contribution") or ""),
                ])
            else:
                parts.append(str(item))
        if profile.get("major"):
            parts.append(str(profile["major"]))
    return _normalize(" ".join(parts))


def _score_mentor(
    wrapped: dict[str, Any],
    profile: dict[str, Any] | None,
    interests: list[str],
    *,
    experience_text: str | None = None,
    normalized_interests: list[str] | None = None,
) -> tuple[int, list[str]]:
    """计算导师与学生的方向匹配参考分（0-100）：研究方向关键词命中、档案共同关键词、科研产出数量加分，

    并生成匹配点说明；为定性启发式分数而非录取概率。可传入预计算的经历文本与归一化兴趣避免重复计算。
    """

    data = wrapped.get("data") or {}
    mentor_interests = [str(x) for x in (data.get("research_interests") or [])]
    mentor_text = _normalize(" ".join(mentor_interests + [str(data.get("lab") or ""), str(data.get("title") or ""), wrapped.get("title") or ""]))
    score = 40.0 if interests else 50.0
    points: list[str] = []

    matched_interests: list[str] = []
    normalized = normalized_interests if normalized_interests is not None else [_normalize(interest) for interest in interests]
    for interest, interest_norm in zip(interests, normalized):
        if interest_norm and interest_norm in mentor_text:
            matched_interests.append(interest)
    if matched_interests:
        score += min(36.0, 14.0 * len(matched_interests))
        for interest in matched_interests[:4]:
            points.append(f"研究方向匹配：{interest}")
    elif interests:
        points.append("研究方向关键词未直接命中，建议人工核对导师近期论文")

    if experience_text is None:
        experience_text = _profile_experience_text(profile)
    experience_hits = 0
    for keyword in ("机器学习", "深度学习", "强化学习", "计算机视觉", "自然语言", "人工智能", "数据", "算法", "python"):
        if keyword in experience_text and keyword in mentor_text:
            experience_hits += 1
            points.append(f"经历与导师方向共同涉及：{keyword}")
    score += min(18.0, experience_hits * 6.0)
    if profile:
        total_research = len(profile.get("research_experiences") or []) + len(profile.get("publications") or [])
        score += min(8.0, total_research * 3.0)
    score = int(round(max(0.0, min(100.0, score))))
    if not points:
        points.append("公开信息有限，匹配点需结合导师个人主页进一步核对")
    return score, points


def _suggested_experiences(profile: dict[str, Any] | None) -> list[str]:
    """从档案提取可在套磁中重点介绍的科研/项目/论文/兴趣要点；无档案或缺失时给出中性说明。"""

    if not profile:
        return ["尚未填写个人档案，建议先补充科研/项目经历。"]
    suggestions: list[str] = []
    for item in (profile.get("research_experiences") or [])[:3]:
        if isinstance(item, dict):
            title = item.get("title") or item.get("name")
            role = item.get("role")
            intro = str(item.get("project_intro") or item.get("project_description") or item.get("intro") or "")[:120]
            contribution = str(item.get("contribution") or item.get("description") or "")[:100]
            detail = "：".join(filter(None, [str(title or ""), str(role or "")]))
            if intro:
                detail += f"（{intro}）"
            if contribution:
                detail += f"；贡献：{contribution}"
            suggestions.append(detail or "科研经历")
        else:
            suggestions.append(str(item))
    for item in (profile.get("projects_internships") or [])[:2]:
        if isinstance(item, dict):
            name = item.get("name")
            if name:
                category = item.get("category") or "项目/实习"
                intro = str(item.get("project_intro") or item.get("project_description") or item.get("description") or item.get("contribution") or "")[:100]
                suggestions.append(f"{category}：{name}" + (f"（{intro}）" if intro else ""))
        else:
            suggestions.append(f"项目/实习：{item}")
    for item in (profile.get("publications") or [])[:2]:
        if isinstance(item, dict) and item.get("title"):
            suggestions.append(f"论文/成果：{item['title']}")
    if profile.get("interests"):
        suggestions.append("研究兴趣：" + "、".join(str(x) for x in profile["interests"][:4]))
    return suggestions or ["档案中尚未填写科研/项目经历，建议先完善个人档案。"]


async def match_mentors(
    db: Session,
    user_id: str,
    *,
    school: str | None = None,
    college: str | None = None,
    research_interests: list[str] | None = None,
    mentor_id: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """导师匹配服务：按条件检索导师（指定 mentor_id 不存在返回 404），计算匹配分与信息缺口、联系注意事项，

    调用模型/降级生成匹配说明，回填引用与可信度标记，联动进度并落库。
    """

    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    profile = progress_service.attach_resume_to_profile(db, user_id, profile)
    interests = list(research_interests or (profile or {}).get("interests") or [])
    loader = get_loader()

    results = mentor_import_service.search_mentors_merged(
        db,
        school=school,
        college=college,
        research_interests=None if mentor_id else interests,
        mentor_id=mentor_id,
        limit=limit if not mentor_id else 1,
        loader=loader,
    )
    # 显式指定导师但知识库查无此人时返回 404，避免返回不存在的公开信息
    if mentor_id and not results:
        raise AppError(404, "mentor_not_found", "未找到该导师的公开信息，请检查导师编号或稍后重试")

    matches: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    experience_text = _profile_experience_text(profile)
    normalized_interests = [_normalize(interest) for interest in interests]
    suggested_experiences = _suggested_experiences(profile)
    for wrapped, _score in results:
        score, points = _score_mentor(
            wrapped,
            profile,
            interests,
            experience_text=experience_text,
            normalized_interests=normalized_interests,
        )
        data = wrapped.get("data") or {}
        # 公开信息缺失时如实说明暂未收录，不虚构联系方式、招生信息或论文
        info_gaps: list[str] = []
        if not data.get("public_contact"):
            info_gaps.append("导师公开联系方式暂未收录")
        if not data.get("recruitment_info"):
            info_gaps.append("导师公开招生信息暂未收录")
        if not data.get("recent_publications"):
            info_gaps.append("导师近期公开论文暂未收录")
        contacts = []
        if data.get("public_contact"):
            contacts.append(f"公开联系方式：{data['public_contact']}（请使用公开渠道）")
        else:
            contacts.append("可通过学院官网或个人主页公布的公开渠道联系。")
        contacts.extend([
            "发送前核对导师公开信息，邮件中引用论文请核对原文。",
        ])
        research_note = (
            f"导师公开研究方向为：{'、'.join(str(x) for x in (data.get('research_interests') or [])) or '暂无公开信息'}；"
            f"你的研究兴趣为：{'、'.join(interests) or '尚未填写'}。以上匹配为关键词层面的定性分析，可结合导师近期公开论文进一步核对。"
        )
        matches.append(
            {
                "mentor": _mentor_subset(wrapped),
                "match_score": score,
                "match_points": points,
                "suggested_experiences": suggested_experiences,
                "info_gaps": info_gaps,
                "contact_notes": contacts,
                "research_match_note": research_note,
                "credibility": wrapped.get("credibility"),
                "credibility_label": wrapped.get("credibility_label"),
            }
        )
        entries.append(wrapped)

    matches.sort(key=lambda m: (-m["match_score"], m["mentor"].get("name") or ""))

    admission_entries = entries
    if not entries:
        # 空结果时仍取同院校/方向条目用于说明缺失情况
        admission_entries = retrieve_admission_info(
            school=school, college=college, research_interests=interests, include_universities=False, include_mentors=True, limit=4, loader=loader
        )

    result, ctx = await generate_narrative(
        mode="mentor",
        question="请分析这些导师的研究方向与我的经历是否匹配",
        profile=profile,
        policy_entries=[],
        admission_entries=admission_entries,
    )
    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    has_missing = any(m["info_gaps"] for m in matches) or not matches
    credibility_flags = flags_from_citations(ctx["citations"], ["ai_suggestion"] + (["missing_info"] if has_missing else []))

    response: dict[str, Any] = {
        "matches": matches,
        "narrative": content,
        "citations": ctx["citations"],
        "credibility_flags": credibility_flags,
        "meta": meta_from_result(
            result,
            truncated_context=ctx["truncated_context"],
            credibility_adjusted=adjustments["credibility_adjusted"],
        ),
    }
    if adjustments["probability_adjusted"]:
        response["meta"]["probability_adjusted"] = True

    if matches:
        progress_service.advance_progress(db, user_id, "mentor_contact", "in_progress", "已生成导师匹配结果，可继续撰写套磁邮件")
    save_service_run(
        db,
        user_id,
        "mentor_match",
        {"school": school, "college": college, "research_interests": interests, "mentor_id": mentor_id, "limit": limit},
        response,
    )
    return response
