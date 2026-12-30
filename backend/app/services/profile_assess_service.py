"""个人保研画像 / 背景评估服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ProfileAssessment, ServiceRun, utcnow
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.knowledge.retrievers import retrieve_admission_info, retrieve_policies
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import flags_from_citations
from app.services import profile_assess_rules, progress_service
from app.services.narrative import generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import completeness_from_dict, get_profile, PROFILE_COMPONENTS


def _build_dimensions(profile: dict[str, Any] | None, completeness: float) -> dict[str, Any]:
    """基于档案确定性生成六维度评估（学业/科研/竞赛/英语/专业匹配/综合）。

    规则见 `profile_assess_rules`：输出兼容 `level` 与展示用 `band/level_label/weight`，
    未填档案返回 unknown。
    """

    if not profile:
        dimensions = profile_assess_rules.assess_profile({}, completeness)
        for key in ("academic", "research", "competition", "english", "major_fit"):
            dimensions[key] = profile_assess_rules.unknown_dimension(
                "尚未填写个人档案，暂无法评估。",
                weight=profile_assess_rules.WEIGHTS.get(key),
            )
        dimensions["overall"] = profile_assess_rules.build_dimension(
            20,
            "unknown",
            "档案信息缺失，请先完善个人背景档案。",
            [],
            weight=1.0,
        )
        return dimensions
    return profile_assess_rules.assess_profile(profile, completeness)


def _merge_override(current: dict[str, Any] | None, override: dict[str, Any] | None) -> dict[str, Any] | None:
    """将 `profile_override` 中允许的档案字段合并到当前档案副本用于临时计算，不修改数据库。"""

    if override is None:
        return current
    base = dict(current or {})
    allowed = {
        "undergrad_school", "college", "major", "grade", "enrollment_year", "gpa", "gpa_scale",
        "rank_percent", "rank_text", "cet4", "cet6", "research_experiences", "publications",
        "competitions", "projects_internships", "interests", "target_schools", "target_regions", "extra_notes",
    }
    for key, value in override.items():
        if key in allowed:
            base[key] = value
    return base


async def assess_profile(
    db: Session,
    user_id: str,
    *,
    message: str | None = None,
    profile_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """个人保研画像/背景评估服务：读取当前用户档案并按需合并临时 override（不落库），计算完整度与六维度结果，

    生成优势、短板、建议与下一步行动；按学校条件检索政策/招生上下文，
    调用模型/降级生成叙述，回填引用、credibility_flags 与 meta，并落库 service_runs。
    """

    # 按当前 user_id 读取档案；profile_override 只合并到本次副本，不写入数据库也不影响其他用户
    row = get_profile(db, user_id)
    current = profile_to_dict(row)
    profile = _merge_override(current, profile_override)

    # 直接基于已构造的档案字典计算完整度，避免重复转换 ORM 对象；未建档/override 结果与原逻辑一致
    if profile is None:
        completeness, missing_labels = 0.0, [label for _k, label in PROFILE_COMPONENTS]
    else:
        completeness, missing_labels = completeness_from_dict(profile)

    dimensions = _build_dimensions(profile, completeness)
    strong_dimension_count = sum(1 for key in profile_assess_rules.WEIGHTS if dimensions[key].get("band") == "strong")
    strengths = [
        f"{label}：" + dimensions[key]["summary"]
        for key, label in (("academic", "学业竞争力"), ("research", "科研竞争力"), ("competition", "竞赛竞争力"), ("english", "英语能力"), ("major_fit", "专业匹配"))
        if dimensions[key].get("band") == "strong"
    ]
    if not strengths and profile:
        strengths.append("已建立个人背景档案，可在此基础上继续补充与验证各项条件。")

    gaps = [f"缺少{label}" for label in missing_labels]
    dimension_labels = (
        ("academic", "学业竞争力"),
        ("research", "科研竞争力"),
        ("competition", "竞赛竞争力"),
        ("english", "英语能力"),
        ("major_fit", "专业匹配"),
    )
    for key, label in dimension_labels:
        level = dimensions[key]["level"]
        summary = dimensions[key]["summary"]
        if level == "weak":
            gaps.append(f"{label}相对薄弱：{summary}")
        elif level == "unknown":
            gaps.append(f"{label}信息不足：{summary}")
        elif level == "medium":
            gaps.append(f"{label}仍有提升空间：{summary}")
    # 即使五个维度均较强，也给出可执行的冲刺建议，避免“只显示优势、没有待补充项”。
    if not gaps:
        gaps.append("暂未发现明确硬性短板，但目标院校竞争与学院当年细则仍需逐条核对。")
        gaps.append("建议补充目标院校近一年夏令营/预推免申请条件，找出相对薄弱的一项作为下一阶段重点。")
    if profile and completeness < 1.0:
        gaps.append(f"档案仍有 {len(missing_labels)} 项信息待补充，可继续完善完整度。")

    recommendations = [
        "对照所在学院当年推免实施细则，逐条核对资格、排名、综合评价与材料要求。",
        "将已有科研、竞赛与项目经历整理为可量化的一页简历，突出个人贡献。",
        "根据目标研究方向核对目标院校当年夏令营/预推免通知，不依赖单一排名做决策。",
    ]
    if not profile or completeness < 0.6:
        recommendations.insert(0, "优先完善个人背景档案中的院校、专业、年级、GPA/排名、英语、科研与兴趣方向。")
    if dimensions["research"]["level"] in {"weak", "unknown"}:
        recommendations.append("大二/大三阶段可先参与一项真实科研或课程项目，形成可展示的阶段成果。")
    if dimensions["english"]["level"] in {"weak", "unknown"}:
        recommendations.append("尽快准备四六级并记录成绩，满足多数院校的基本英语要求。")

    next_actions = [
        {"task": "完善个人背景档案中缺失字段", "suggested_time": "本周内", "reference": "我的保研进度 / 个人背景档案"},
        {"task": "核对所在学院当年推免实施细则并逐条比对", "suggested_time": "本学期内", "reference": "苏大政策咨询"},
        {"task": "整理科研/项目/竞赛材料并更新简历", "suggested_time": "1-2 个月内", "reference": "科研经历提升"},
        {"task": "查看目标院校夏令营/预推免公开通知", "suggested_time": "每年 3-8 月关注", "reference": "夏令营信息查询"},
    ]

    college = (profile or {}).get("college")
    school = (profile or {}).get("undergrad_school")
    is_suda = profile is None or not school or "苏州" in str(school)
    policy_entries = (
        retrieve_policies(college=college, question=message or "保研背景评估 推免条件", school="苏州大学", limit=3)
        if is_suda
        else []
    )
    admission_entries = []
    if profile and (profile.get("target_schools") or profile.get("interests")):
        admission_entries = retrieve_admission_info(
            research_interests=profile.get("interests") or None,
            limit=4,
        )

    # 叙述由模型或降级模板生成；个人简历文本只注入模型上下文，不改变确定性维度计算
    narrative_profile = progress_service.attach_resume_to_profile(db, user_id, profile)
    result, ctx = await generate_narrative(
        mode="profile",
        question=message or "请根据我的档案评估保研背景与竞争力",
        profile=narrative_profile,
        policy_entries=policy_entries,
        admission_entries=admission_entries,
    )
    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    credibility_flags = flags_from_citations(ctx["citations"], ["ai_suggestion"] + (["missing_info"] if gaps else []))

    response: dict[str, Any] = {
        "assessment": {
            "dimensions": dimensions,
            "radar": [
                {
                    "key": key,
                    "label": label,
                    "score": dimensions[key]["score"],
                    "level": dimensions[key]["level"],
                    "band": dimensions[key].get("band"),
                    "level_label": dimensions[key].get("level_label"),
                }
                for key, label in dimension_labels
            ],
            "weights": dict(profile_assess_rules.WEIGHTS),
            "rubric_version": profile_assess_rules.RUBRIC_VERSION,
            "summary": {
                "completeness": completeness,
                "strength_count": strong_dimension_count,
                "gap_count": len(gaps),
                "overall_score": dimensions["overall"]["score"],
            },
            "strengths": strengths,
            "gaps": gaps,
            "recommendations": recommendations,
            "next_actions": next_actions,
            "narrative": content,
        },
        "recommended_mode": "planning",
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
    run_id = save_service_run(db, user_id, "profile_assess", {"message": message, "has_override": profile_override is not None}, response)
    now = utcnow()
    response["assessment_id"] = run_id
    response["created_at"] = now.isoformat()
    response["updated_at"] = now.isoformat()
    # 每个用户只保留最新一份背景评估；再次点击评估时覆盖更新，而不是新增长期结果。
    saved = db.get(ProfileAssessment, user_id)
    if saved is None:
        saved = ProfileAssessment(user_id=user_id, created_at=now)
        db.add(saved)
    saved.assessment_id = run_id
    saved.response = response
    saved.updated_at = now
    db.commit()
    return response


def get_assessment(db: Session, user_id: str) -> dict[str, Any]:
    """读取当前用户已保存的最新背景评估；无评估时返回空结构，不触发任何模型调用。"""

    row = db.get(ProfileAssessment, user_id)
    if row is not None and isinstance(row.response, dict):
        payload = dict(row.response)
        payload.setdefault("assessment", {})
        payload.setdefault("citations", [])
        payload.setdefault("credibility_flags", [])
        payload.setdefault("meta", {})
        payload["created_at"] = payload.get("created_at") or (row.created_at.isoformat() if row.created_at else None)
        payload["updated_at"] = payload.get("updated_at") or (row.updated_at.isoformat() if row.updated_at else None)
        payload["has_assessment"] = bool(payload.get("assessment"))
        return payload

    # 兼容升级前已经写入 service_runs 的历史评估，不重新调用模型。
    legacy = db.scalars(
        select(ServiceRun)
        .where(ServiceRun.user_id == user_id, ServiceRun.service == "profile_assess")
        .order_by(ServiceRun.created_at.desc())
        .limit(1)
    ).first()
    if legacy is not None and isinstance(legacy.response, dict):
        payload = dict(legacy.response)
        payload.setdefault("assessment", {})
        payload.setdefault("citations", [])
        payload.setdefault("credibility_flags", [])
        payload.setdefault("meta", {})
        payload["assessment_id"] = legacy.id
        payload["created_at"] = legacy.created_at.isoformat() if legacy.created_at else None
        payload["updated_at"] = legacy.created_at.isoformat() if legacy.created_at else None
        payload["has_assessment"] = bool(payload.get("assessment"))
        payload["legacy"] = True
        return payload

    return {"assessment": None, "citations": [], "credibility_flags": [], "meta": {}, "has_assessment": False}
