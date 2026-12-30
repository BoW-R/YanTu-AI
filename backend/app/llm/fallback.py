"""本地降级 / 本地知识库生成器：按工作模式输出确定性结构化内容。"""
from __future__ import annotations

from typing import Any

from app.llm.base import LLMRequest, LLMResult
from app.prompts import (
    LOCAL_ANALYSIS_PREFIX,
    NOT_CONFIGURED_NOTICE,
    UPSTREAM_FALLBACK_NOTICE,
)


def _citation_line(citation: dict[str, Any]) -> str:
    """将单条引用格式化为列表项：标题、适用年份、来源名称与链接（占位防缺失）。"""

    year = citation.get("year") if citation.get("year") is not None else "未标注"
    source = citation.get("source") or {}
    name = source.get("name") or "来源未注明"
    url = source.get("url")
    url_part = f"（{url}）" if url else "（未提供公开链接）"
    return f"- {citation.get('title')}｜适用年份 {year}｜来源：{name}{url_part}"


def _citations_section(citations: list[dict[str, Any]]) -> str:
    """生成“数据依据”章节；无引用时说明暂未收录相关信息。"""

    if not citations:
        return "暂无命中来源，相关信息暂未收录。"
    return "\n".join(_citation_line(c) for c in citations)


def _profile_summary(profile: dict[str, Any] | None) -> str:
    """将学生档案压缩为若干要点行；未建档或字段不足时返回明确的补充提示。"""

    if not profile:
        return "当前尚未填写学生档案，以下分析为通用分析，请先完善个人背景档案以获得个性化结论。"
    lines = []
    for label, key in (
        ("本科院校", "undergrad_school"),
        ("学院", "college"),
        ("专业", "major"),
        ("年级", "grade"),
    ):
        if profile.get(key):
            lines.append(f"- {label}：{profile[key]}")
    if profile.get("gpa") is not None:
        lines.append(f"- GPA：{profile['gpa']}")
    if profile.get("rank_percent") is not None:
        lines.append(f"- 专业排名：前{profile['rank_percent']}%")
    if profile.get("cet4") is not None:
        lines.append(f"- CET-4：{profile['cet4']}")
    if profile.get("cet6") is not None:
        lines.append(f"- CET-6：{profile['cet6']}")
    if profile.get("interests"):
        lines.append(f"- 感兴趣方向：{'、'.join(str(x) for x in profile['interests'])}")
    return "\n".join(lines) if lines else "学生档案仅有部分字段，请补充院校、专业、年级、成绩排名与科研经历。"


def _policy_response(meta: dict[str, Any]) -> str:
    """政策模式本地知识生成模板：区分学校资格、学院条件、校外接收与个人竞争力，并拼接引用与下一步行动。"""

    citations = meta.get("citations") or []
    policy_text = meta.get("retrieved_policy") or ""
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        "以下为基于本地政策资料的分析，区分「学校推免资格」「学院推荐条件」「校外接收条件」与「个人录取竞争力」。\n\n"
        "## 一、学校推免资格（官方规定）\n"
        "苏州大学校级推免管理办法规定学校推免资格、申请条件、名额下达方式与公示流程，具体内容见学校教务处正式文件。"
        + ("已检索到相关校级/学院政策条目，详见下方“数据依据”。" if citations else "当前未检索到对应政策条目，暂时无法确认具体条款。")
        + "\n\n## 二、学院推荐条件（官方规定，仅限同学院）\n"
        + (
            "以下为检索到的同学院/校级政策依据，不得与其他学院规则混用：\n" + policy_text
            if citations
            else "未检索到该学院当年推免细则，请确认学院名称或查看学院官网最新通知；不得推测具体排名、加分或材料要求。"
        )
        + "\n\n## 三、校外高校接收推免生条件\n"
        "校外高校接收条件由目标院校研究生院及学院当年通知决定，需结合目标院校夏令营/预推免通知核对；当前资料未收录当年通知时说明尚未发布或暂未收录。\n\n"
        "## 四、个人录取竞争力（AI分析建议）\n"
        "个人竞争力应从学业排名、科研经历、竞赛、英语与专业匹配度综合判断，不能仅凭单一指标；是否满足某项资格须结合官方当年文件核验后确认，本文不给出确定性“符合/不符合”结论。\n\n"
        "## 数据依据\n"
        + _citations_section(citations)
        + "\n\n## 下一步行动\n"
        "- 核对所在学院当年推免实施细则原文与适用届别。\n"
        "- 将学院要求与个人成绩单、排名证明逐条对照，缺失信息可在档案中补充。\n"
        "- 如目标为校外院校，另行检索目标院校当年夏令营/预推免通知。"
    )


def _profile_response(meta: dict[str, Any]) -> str:
    """背景评估模式本地知识生成模板：输出分维度评估要点、数据依据与可执行建议。"""

    profile = meta.get("student_profile")
    citations = meta.get("citations") or []
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        "基于当前已填写的个人档案，给出分维度背景评估与可执行提升建议。\n\n"
        "## 学生个人情况分析\n"
        f"{_profile_summary(profile)}\n\n"
        "## 分维度评估\n"
        "- 学业竞争力：以 GPA 与专业排名为核心，可对照所在学院当年推免细则确认是否达到推荐门槛。\n"
        "- 科研竞争力：关注科研项目参与深度、产出（论文/报告/专利）与问题意识；经历不足时优先补充真实项目。\n"
        "- 竞赛竞争力：关注与专业相关的学科竞赛级别、角色与成果，避免堆砌无关奖项。\n"
        "- 英语能力：结合四六级成绩与目标院校要求评估，未填写时说明暂未提供。\n"
        "- 专业背景匹配度：结合目标研究方向与目标院校公开信息综合判断。\n"
        "- 综合申请竞争力：以定性判断为主，不给出精确录取概率。\n\n"
        "## 数据依据\n"
        + _citations_section(citations)
        + "\n\n## 具体建议与下一步行动\n"
        "- 当前情况：补齐档案中的缺失字段（科研经历、竞赛、英语、目标方向等）。\n"
        "- 改进方向：对照学院当年推免细则，优先提升学业排名与真实科研经历。\n"
        "- 具体任务：梳理已有项目并形成一页简历；每学期推进一项可展示的科研或竞赛成果。\n"
        "- 建议时间：大二重点打基础，大三上整理材料并明确目标，大三下跟踪夏令营通知。"
    )


def _positioning_response(meta: dict[str, Any]) -> str:
    """院校定位模式本地知识生成模板：按冲刺/匹配/拓展定性说明，不使用精确录取概率。"""

    citations = meta.get("citations") or []
    profile = meta.get("student_profile") or {}
    interests = profile.get("interests") or meta.get("research_interests") or []
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        "以下为基于公开招生信息与个人背景的定性定位分析，按冲刺、匹配与拓展分组，不给出精确录取概率。\n\n"
        "## 学生个人情况分析\n"
        f"{_profile_summary(profile)}\n"
        f"- 目标研究方向：{'、'.join(str(x) for x in interests) if interests else '暂未填写'}\n\n"
        "## 院校定位思路\n"
        "- 冲刺院校：院校层次相对当前背景偏高，但目标方向在公开学院/导师方向中有命中，可作为冲刺尝试。\n"
        "- 匹配院校：目标方向在全校相关学院/导师方向中命中，院校层次与个人背景较为契合，可作为重点申请。\n"
        "- 拓展院校：当前背景相对院校层次更充足，或方向仅部分命中，用于扩大申请范围与增加选择。\n"
        "- 匹配范围：按人工智能、电子信息、自动化、控制等学院公开方向与导师方向跨学院匹配，不按单一专业名称硬过滤；分组不代表录取概率。\n\n"
        "## 数据依据（院校招生信息）\n"
        + _citations_section(citations)
        + "\n\n## 下一步行动\n"
        "- 逐所核对目标院校当年夏令营/预推免通知的申请条件与材料清单。\n"
        "- 针对每所院校补充：专业匹配说明、个人优势与需补材料。\n"
        "- 如目标院校公开信息暂未收录，可调整筛选条件或补充意向院校后重新检索。"
    )


def _admissions_response(meta: dict[str, Any]) -> str:
    """招生通知模式本地知识生成模板：说明当前年份、非当年资料与缺失信息处理。"""

    citations = meta.get("citations") or []
    current_year = meta.get("current_year")
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        f"以下为本地资料中检索到的夏令营/预推免/招生通知条目（当前年份：{current_year}）。非当年通知会注明适用年份，未检索到当年通知时说明尚未发布或暂未收录，不推测日期。\n\n"
        "## 检索结果与数据依据\n"
        + _citations_section(citations)
        + "\n\n## 使用建议\n"
        "- 可优先查看高校研究生院与学院官网原始通知。\n"
        "- 查看原始通知时核对报名起止、活动时间与申请材料。\n"
        "- 往年通知请结合适用年份区分使用。"
    )


def _mentor_response(meta: dict[str, Any]) -> str:
    """导师匹配模式本地知识生成模板：说明匹配点、需补充信息与联系注意事项，不虚构联系方式或论文。"""

    citations = meta.get("citations") or []
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        "以下为基于导师公开信息与学生档案的匹配分析。公开联系方式或招生信息暂未收录时会如实说明，不虚构联系方式或招生意向。\n\n"
        "## 研究方向匹配点\n"
        "根据检索到的导师公开研究方向与学生档案中的研究兴趣/科研经历进行关键词比对；具体匹配点请结合下方条目逐条核对。\n\n"
        "## 数据依据（导师公开信息）\n"
        + _citations_section(citations)
        + "\n\n## 要补充了解的信息\n"
        "- 导师近期论文与在研课题（可参考个人主页/学院官网）。\n"
        "- 实验室招生名额与培养方式（可参考官方公开信息）。\n\n"
        "## 联系注意事项\n"
        "- 邮件中只陈述真实经历，不夸大、不虚构论文或项目。\n"
        "- 引用导师公开研究成果时可核对原文，避免张冠李戴。\n"
        "- 系统仅生成草稿，不会自动发送邮件。"
    )


def _email_response(meta: dict[str, Any]) -> str:
    """套磁邮件模式本地知识生成模板：基于档案生成中英文草稿式正文，提示仅草稿不发送。"""

    profile = meta.get("student_profile") or {}
    citations = meta.get("citations") or []
    mentor_name = meta.get("mentor_name") or "老师"
    school = profile.get("undergrad_school") or "（本科院校）"
    major = profile.get("major") or "（专业）"
    research = profile.get("research_experiences") or []
    exp_text = "；".join(
        str(item.get("title") if isinstance(item, dict) else item) for item in research[:2]
    ) or "（请补充科研经历）"
    return (
        "## 邮件主题\n"
        f"【套磁草稿】{school}{major}本科生关于报考研究生的咨询\n\n"
        "## 邮件正文（中文草稿）\n"
        f"尊敬的{mentor_name}：\n\n"
        f"您好！我是{school}{major}本科生，对您的研究方向很感兴趣。"
        f"我在本科阶段参与过：{exp_text}。\n\n"
        "我已阅读您公开的学术资料（详见下方数据依据），希望有机会进一步了解您课题组的培养方向，并请教我目前背景与相关方向的契合度。\n\n"
        "附件为我的个人简历与成绩单，感谢您在百忙之中审阅。\n\n"
        "此致\n敬礼！\n\n"
        "（学生姓名）\n\n"
        "## 注意事项\n"
        "- 这是生成的中文邮件草稿，请结合真实经历补充细节后再使用。\n"
        "- 只引用导师真实公开成果；系统不会自动发送邮件。\n\n"
        "## 数据依据\n"
        + _citations_section(citations)
    )


def _planning_response(meta: dict[str, Any]) -> str:
    """长期规划模式本地知识生成模板：按年级给出分阶段任务与下一步行动。"""

    profile = meta.get("student_profile") or {}
    citations = meta.get("citations") or []
    grade = str(profile.get("grade") or "")
    if "大一" in grade or "freshman" in grade.lower():
        focus = "学业基础、专业排名、英语能力与科研探索"
    elif "大二" in grade or "sophomore" in grade.lower():
        focus = "稳固专业排名、推进科研项目、准备竞赛与英语考试"
    elif "大三" in grade or "junior" in grade.lower():
        focus = "明确研究方向、整理科研经历、准备申请材料并关注夏令营通知"
    else:
        focus = "核对推免资格与材料、跟踪夏令营/预推免通知、准备面试与导师联系"
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        f"结合当前年级与档案，当前阶段重点为：{focus}。\n\n"
        "## 学生个人情况分析\n"
        f"{_profile_summary(profile)}\n\n"
        "## 分阶段任务\n"
        "1. 近期：补齐个人档案与成绩/排名材料，核对所在学院推免细则。\n"
        "2. 中期：围绕目标方向推进一项真实科研或项目，形成可展示成果。\n"
        "3. 申请季：跟踪目标院校夏令营/预推免通知，准备简历、个人陈述与推荐信。\n\n"
        "## 数据依据\n"
        + _citations_section(citations)
        + "\n\n## 下一步行动\n"
        "- 在“我的保研进度”中更新当前完成状态与下一步计划。\n"
        "- 如需细化，请补充目标院校、研究方向与当前薄弱环节。"
    )


def _general_response(meta: dict[str, Any]) -> str:
    """通用模式本地知识生成模板：介绍平台能力、档案摘要、数据依据与引导入口。"""

    citations = meta.get("citations") or []
    return (
        f"{LOCAL_ANALYSIS_PREFIX}\n\n"
        "## 核心结论\n"
        "我是研途智策，可提供个人保研画像、苏大推免政策分析、院校定位、夏令营/预推免信息检索、导师匹配、套磁邮件草稿与长期规划等服务。\n\n"
        "## 学生个人情况分析\n"
        f"{_profile_summary(meta.get('student_profile'))}\n\n"
        "## 数据依据\n"
        + _citations_section(citations)
        + "\n\n## 下一步行动\n"
        "你可以完善个人档案后，从首页快捷入口或快捷提问开始：保研背景评估、苏大政策咨询、院校定位、夏令营查询、导师匹配或套磁邮件辅导。"
    )


RESPONDERS = {
    "policy": _policy_response,
    "profile": _profile_response,
    "positioning": _positioning_response,
    "admissions": _admissions_response,
    "mentor": _mentor_response,
    "email": _email_response,
    "planning": _planning_response,
    "general": _general_response,
}


class FallbackProvider:
    """未配置凭证或上游失败时返回本地知识库整理结果，不抛异常。"""

    provider_name = "fallback"

    async def complete(self, request: LLMRequest) -> LLMResult:
        """根据 `request.metadata` 中的 mode/service 选择本地知识生成模板并生成 LLMResult；

        未配置返回 `fallback_reason=not_configured` 与未配置提示，上游失败保留 `upstream_error`/`timeout` 并附降级提示。
        """

        meta = request.metadata or {}
        mode = meta.get("mode") or "general"
        service = meta.get("service")
        if service == "planning" and mode == "profile":
            mode = "profile"
        responder = RESPONDERS.get(mode, _general_response)
        content = responder(meta)
        reason = meta.get("fallback_reason") or "not_configured"
        notice = UPSTREAM_FALLBACK_NOTICE if reason in {"upstream_error", "timeout"} else NOT_CONFIGURED_NOTICE
        return LLMResult(
            content=content,
            provider="fallback",
            model=None,
            degraded=True,
            fallback_reason=reason,
            notice=notice,
            truncated_context=bool(meta.get("truncated_context")),
        )
