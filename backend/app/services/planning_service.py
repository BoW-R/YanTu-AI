"""长期保研准备规划服务：按年级/阶段生成可执行任务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.knowledge.retrievers import retrieve_policies
from app.services import progress_service
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import flags_from_citations
from app.services.narrative import generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile


def _grade_stage(grade: str | None) -> str:
    """将档案中的年级文本映射为 freshman/sophomore/junior/senior/unknown 阶段，支持中英文写法。"""

    value = str(grade or "")
    lower = value.lower()
    if "大一" in value or "freshman" in lower:
        return "freshman"
    if "大二" in value or "sophomore" in lower:
        return "sophomore"
    if "大三" in value or "junior" in lower:
        return "junior"
    if "大四" in value or "senior" in lower:
        return "senior"
    return "unknown"


def _build_stages(stage: str, horizon: str) -> list[dict[str, Any]]:
    """按年级阶段与 horizon（当前学期/一年/本科全程）生成本地确定性分阶段任务列表，每阶段附来源提示。"""

    source_note = "时间节点结合高校及学院当年安排"
    if stage == "freshman":
        stages = [
            {
                "period": "大一下—大二上",
                "focus": "夯实学业基础与英语能力",
                "tasks": [
                    {"task": "保持专业课成绩，关注专业排名变化", "due_hint": "每学期末", "reference": "学院推免细则中的学业成绩要求"},
                    {"task": "完成英语四六级并记录成绩", "due_hint": "按学校考试安排", "reference": "目标院校英语要求"},
                    {"task": "了解专业方向，参与课程项目或科研兴趣小组", "due_hint": "本学期内", "reference": "学院公开科研项目/导师信息"},
                ],
            },
            {
                "period": "大二下—大三上",
                "focus": "积累科研与竞赛经历，明确方向",
                "tasks": [
                    {"task": "围绕感兴趣方向完成一项真实科研或项目", "due_hint": "1-2 个学期", "reference": "导师公开研究方向/课程项目"},
                    {"task": "选择与专业相关的竞赛并记录角色与成果", "due_hint": "按竞赛年度安排", "reference": "竞赛官方通知"},
                    {"task": "整理个人简历与成果清单", "due_hint": "大三上结束前", "reference": "我的保研进度"},
                ],
            },
        ]
    elif stage == "sophomore":
        stages = [
            {
                "period": "当前学期（大二）",
                "focus": "稳固专业排名，补齐英语与科研基础",
                "tasks": [
                    {"task": "对照学院往年推免细则核查学业成绩与排名差距", "due_hint": "本学期内", "reference": "苏大政策咨询"},
                    {"task": "准备并参加英语四六级考试", "due_hint": "按学校考试安排", "reference": "目标院校英语要求"},
                    {"task": "加入或推进一项科研/课程项目，形成阶段性总结", "due_hint": "本学期至下学期", "reference": "科研经历提升"},
                    {"task": "梳理目标研究方向与意向院校", "due_hint": "大二结束前", "reference": "院校智能定位"},
                ],
            },
            {
                "period": "大二暑假—大三上",
                "focus": "形成可展示成果，准备申请材料",
                "tasks": [
                    {"task": "争取科研项目成果或论文/报告产出（不得虚构）", "due_hint": "大三上", "reference": "导师与项目公开信息"},
                    {"task": "完善个人档案与一页简历", "due_hint": "大三上开学前", "reference": "个人背景档案"},
                    {"task": "关注目标院校往年夏令营/预推免要求，提前核对材料", "due_hint": "大三上", "reference": "夏令营信息查询"},
                ],
            },
        ]
    elif stage == "junior":
        stages = [
            {
                "period": "大三上",
                "focus": "明确方向、整理经历、准备材料",
                "tasks": [
                    {"task": "核对所在学院当年推免实施细则与资格条件", "due_hint": "当年细则发布后尽快核对", "reference": "苏大政策咨询"},
                    {"task": "整理科研、竞赛、项目经历并完成一页简历", "due_hint": "本学期内", "reference": "个人背景档案"},
                    {"task": "确定冲刺/匹配/拓展院校清单", "due_hint": "大三上结束前", "reference": "院校智能定位"},
                    {"task": "准备个人陈述、推荐信与成绩/排名证明", "due_hint": "大三寒假前", "reference": "目标院校申请材料要求"},
                ],
            },
            {
                "period": "大三下",
                "focus": "关注夏令营通知、提交申请、准备面试",
                "tasks": [
                    {"task": "跟踪目标院校当年夏令营/预推免通知与截止时间", "due_hint": "每年 3-8 月", "reference": "夏令营信息查询"},
                    {"task": "按院校要求逐项准备并提交申请材料", "due_hint": "各院校报名截止前", "reference": "目标院校官方通知"},
                    {"task": "筛选目标导师并准备个性化套磁邮件草稿", "due_hint": "提交申请前后", "reference": "寻找目标导师/导师套磁辅导"},
                ],
            },
            {
                "period": "预推免/正式推免阶段（大四上）",
                "focus": "跟踪补录与预推免、完成正式推免流程",
                "tasks": [
                    {"task": "关注目标院校预推免报名与考核安排", "due_hint": "当年通知发布后", "reference": "夏令营信息查询"},
                    {"task": "准备面试与专业基础复习", "due_hint": "考核前", "reference": "目标院校公开信息"},
                    {"task": "在教育部推免服务系统填报志愿并确认待录取", "due_hint": "系统开放期间", "reference": "官方推免服务系统通知"},
                ],
            },
        ]
    else:
        stages = [
            {
                "period": "近期",
                "focus": "完善档案、核对学院推免政策",
                "tasks": [
                    {"task": "完善个人背景档案（院校、专业、年级、排名、GPA、英语、科研竞赛、兴趣方向）", "due_hint": "本周内", "reference": "个人背景档案"},
                    {"task": "核对所在学院当年推免实施细则", "due_hint": "本学期内", "reference": "苏大政策咨询"},
                ],
            },
            {
                "period": "中期",
                "focus": "提升科研与学业竞争力",
                "tasks": [
                    {"task": "围绕目标方向完成一项真实科研或项目", "due_hint": "1-2 个学期", "reference": "科研经历提升"},
                    {"task": "整理科研、竞赛、项目经历与个人简历", "due_hint": "申请季前", "reference": "个人档案"},
                ],
            },
            {
                "period": "申请季",
                "focus": "定位院校、准备材料与导师联系",
                "tasks": [
                    {"task": "生成冲刺/匹配/拓展院校清单并核对申请条件", "due_hint": "每年 3-6 月关注", "reference": "院校智能定位"},
                    {"task": "跟踪夏令营/预推免通知并准备申请材料", "due_hint": "当年通知发布后", "reference": "夏令营信息查询"},
                    {"task": "筛选导师并生成套磁邮件草稿", "due_hint": "申请前后", "reference": "导师套磁辅导"},
                ],
            },
        ]

    if horizon == "current_semester":
        stages = stages[:1]
    elif horizon == "full_undergrad":
        if stages and stages[-1]["period"] != "预推免/正式推免阶段（大四上）":
            stages.append(
                {
                    "period": "预推免/正式推免阶段",
                    "focus": "关注补录、预推免与正式推免流程",
                    "tasks": [
                        {"task": "跟踪预推免与补录通知", "due_hint": "当年通知发布后", "reference": "夏令营信息查询"},
                        {"task": "完成推免服务系统填报与确认", "due_hint": "系统开放期间", "reference": "官方推免服务系统通知"},
                    ],
                }
            )
    for stage in stages:
        stage["note"] = source_note
    return stages


async def build_planning(
    db: Session,
    user_id: str,
    *,
    horizon: str = "one_year",
    message: str | None = None,
) -> dict[str, Any]:
    """长期保研规划服务：读取档案与阶段任务，仅在苏大/未填院校时检索政策上下文，

    调用模型/降级生成叙述并回填引用、meta，落库 service_runs。
    """

    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    profile = progress_service.attach_resume_to_profile(db, user_id, profile)
    stage_key = _grade_stage((profile or {}).get("grade"))
    stages = _build_stages(stage_key, horizon)

    college = (profile or {}).get("college")
    school = (profile or {}).get("undergrad_school")
    is_suda = profile is not None and (not school or "苏州" in str(school))
    policy_entries = retrieve_policies(college=college, question=message or "推免政策 保研规划", limit=3) if is_suda else []
    # 规划任务本地确定性生成；模型未配置/失败时叙述降级为本地知识生成模板
    result, ctx = await generate_narrative(
        mode="planning",
        question=message or "请结合我的年级与档案制定保研准备规划",
        profile=profile,
        policy_entries=policy_entries,
        admission_entries=[],
    )
    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    credibility_flags = flags_from_citations(ctx["citations"], ["ai_suggestion"])

    response: dict[str, Any] = {
        "stages": stages,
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
    save_service_run(db, user_id, "planning", {"horizon": horizon, "message": message}, response)
    return response
