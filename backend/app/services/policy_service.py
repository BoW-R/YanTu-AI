"""苏大推免政策分析服务（严格按学院隔离，不混用其他学院规则）。

区分学校推免资格、学院推荐条件、校外接收条件与个人竞争力；政策检索由 retrievers.retrieve_policies 保证
仅返回校级与同学院条目；无模型凭证/上游失败时由统一降级层生成本地知识库分析结果，缺失依据写入 missing_data。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.knowledge.retrievers import retrieve_policies
from app.services import progress_service
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import flags_from_citations
from app.services.narrative import generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile


def _policy_summary(entry: dict[str, Any]) -> dict[str, Any]:
    """将政策条目包装裁剪为响应摘要项（含 scope/school/college/年份/来源/可信度）。"""

    data = entry.get("data") or {}
    return {
        "id": entry.get("id"),
        "title": entry.get("title"),
        "scope": data.get("scope"),
        "school": data.get("school"),
        "college": data.get("college"),
        "policy_year": data.get("policy_year"),
        "applicable_year": entry.get("applicable_year"),
        "document_title": data.get("document_title"),
        "summary": data.get("summary"),
        "source": entry.get("source"),
        "credibility": entry.get("credibility"),
        "credibility_label": entry.get("credibility_label"),
        "confidence_note": entry.get("credibility_note"),
    }


async def analyze_policy(
    db: Session,
    user_id: str,
    *,
    college: str | None = None,
    policy_year: int | None = None,
    question: str | None = None,
) -> dict[str, Any]:
    """苏大推免政策分析服务：按学院与年份检索政策（严格学院隔离），提取结构化条款 conditions；

    生成 missing_data 信息缺口（无同学院细则、无当年条目、无结果、校外条件不在范围等），
    调用模型/降级生成 answer，回填引用与可信度标记，联动进度并落库。
    """

    settings = get_settings()
    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    effective_college = (college or (profile or {}).get("college") or "").strip() or None
    year = policy_year or settings.resolved_current_year
    ask = question or f"请分析{effective_college or '苏州大学'}最新推免政策与推免条件"
    school = (profile or {}).get("undergrad_school") or "苏州大学"

    entries = retrieve_policies(college=effective_college, year=year, question=ask, school=school if "苏州" in str(school) else "苏州大学", limit=5)

    conditions: list[dict[str, Any]] = []
    matched: list[dict[str, Any]] = []
    for entry in entries:
        matched.append(_policy_summary(entry))
        data = entry.get("data") or {}
        for clause in data.get("clauses") or []:
            if not isinstance(clause, dict):
                continue
            conditions.append(
                {
                    "topic": clause.get("topic"),
                    "text": clause.get("text"),
                    "article_no": clause.get("article_no"),
                    "policy_id": entry.get("id"),
                    "policy_title": entry.get("title"),
                    "policy_year": data.get("policy_year"),
                    "applicable_year": entry.get("applicable_year"),
                    "credibility": entry.get("credibility"),
                    "credibility_label": entry.get("credibility_label"),
                    "source": entry.get("source"),
                }
            )

    # 信息缺口校验：未指定学院时只能给校级政策；指定学院但未命中同学院细则时不得用校级文件替代
    missing_data: list[str] = []
    if effective_college:
        has_college_policy = any(
            (entry.get("data") or {}).get("scope") == "college"
            and effective_college in str((entry.get("data") or {}).get("college") or "")
            for entry in entries
        )
        if not has_college_policy:
            missing_data.append(f"未检索到 {effective_college} 的学院推免实施细则，学院推荐条件暂未收录。")
    else:
        missing_data.append("未指定学院，当前仅检索到校级政策；补充所属学院后可查看学院推荐条件。")

    has_year_match = any((entry.get("data") or {}).get("policy_year") == year for entry in entries)
    if entries and not has_year_match:
        missing_data.append(f"未检索到适用 {year} 年的政策条目，当前展示其他年份资料。")
    if not entries:
        missing_data.append(f"未检索到 {year} 年相关苏大推免政策，暂时无法确认具体条款。")
    missing_data.append("校外高校接收推免生条件需另行检索目标院校当年通知。")

    result, ctx = await generate_narrative(
        mode="policy",
        question=ask,
        profile=profile,
        policy_entries=entries,
        admission_entries=[],
    )
    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    credibility_flags = flags_from_citations(ctx["citations"], ["ai_suggestion"] + (["missing_info"] if missing_data else []))

    response: dict[str, Any] = {
        "answer": content,
        "matched_policies": matched,
        "conditions": conditions,
        "missing_data": missing_data,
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

    if entries:
        progress_service.advance_progress(db, user_id, "policy", "pending_completion", "已完成一次校内推免政策分析")
    save_service_run(
        db,
        user_id,
        "policy_analysis",
        {"college": effective_college, "policy_year": year, "question": question},
        response,
    )
    return response
