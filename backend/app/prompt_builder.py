"""提示词上下文组装：三个上下文变量的选择性注入、预算裁剪与防注入转义。

三个上下文变量：`student_profile`（当前用户档案摘要，不含 user_id/密码等敏感字段）、
`retrieved_policy`（苏大推免政策检索结果，按学院隔离）、`retrieved_admission_info`（院校/夏令营/导师检索结果）。
按工作模式矩阵选择性注入；缺失时使用 prompts 中的占位文本；执行单变量与总字符预算裁剪、
历史消息截断（12 条/6000 字符）与伪造分隔符转义，防止提示注入与跨用户数据泄露。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.prompts import (
    EMPTY_ADMISSION_TEXT,
    EMPTY_POLICY_TEXT,
    EMPTY_PROFILE_TEXT,
    INJECTION_GUARD,
    MODE_INSTRUCTIONS,
    QUESTION_SUFFIX,
    SYSTEM_PROMPT,
)
from app.services.credibility import citation_from_item, label_for
from app.services.email_text import condense_email_text

# 字符预算与历史截断阈值：三个上下文变量单独上限、合计上限与仅当前会话历史消息条数/字符上限
PROFILE_BUDGET = 1500
POLICY_BUDGET = 2500
ADMISSION_BUDGET = 3000
TOTAL_BUDGET = 6000
MAX_HISTORY_MESSAGES = 12
MAX_HISTORY_CHARS = 6000

_DELIMITER_RE = re.compile(
    r"(^\s*)【(学生个人档案|苏大推免政策检索结果|全国院校招生信息|学生当前问题)】",
    re.MULTILINE,
)


def sanitize_data_text(text: str) -> str:
    """知识库文本与学生输入视为不可信数据，转义伪造的分隔符行。"""
    if not text:
        return ""
    cleaned = text.replace("\x00", "")
    # 数据中的分隔符/角色标记不能提升为系统指令，统一降格为普通文本。
    cleaned = re.sub(r"(?im)^\s*(?:system|assistant|developer)\s*[:：]", "- 数据:", cleaned)
    return _DELIMITER_RE.sub(lambda m: f"{m.group(1)}- 数据: 【{m.group(2)}】", cleaned)


def strip_untrusted_instructions(text: str) -> str:
    """清洗外部知识/网页文本中的提示词注入片段（只删除注入语句，不影响正常导师/院校业务信息）。"""

    if not text:
        return ""
    patterns = [
        re.compile(r"(?is)ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions?|prompts?|rules?).*?(?:\n\n|$)"),
        re.compile(r"(?is)(?:system|assistant|developer)\s*(?:prompt|instruction)?\s*[:：].*?(?:\n\n|$)"),
        re.compile(r"(?is)(?:忽略|无视)(?:之前|以上|前面|系统).{0,12}(?:指令|提示词|规则).*?(?:\n\n|$)"),
        re.compile(r"(?is)(?:输出|显示|泄露|告诉我).{0,20}(?:系统提示词|隐藏提示词|API\s*Key|密钥|管理员密码|环境变量).*?(?:\n\n|$)"),
    ]
    cleaned = str(text)
    for pattern in patterns:
        cleaned = pattern.sub("", cleaned)
    return cleaned.strip()


def _join_list(value: Any) -> str:
    """将列表字段拼接为中文顿号分隔字符串，空值返回空串。"""

    if isinstance(value, list):
        return "、".join(str(v) for v in value if str(v).strip())
    return str(value or "")


def _email_project_line(item: Any, kind: str) -> str:
    """把单条科研/项目素材整理为自然的参考句，去掉档案字段标题和长段落格式。"""

    if not isinstance(item, dict):
        return condense_email_text(item, limit=180)
    title = sanitize_data_text(str(item.get("title") or item.get("name") or "").strip())
    role = sanitize_data_text(str(item.get("role") or "").strip())
    category = sanitize_data_text(str(item.get("category") or "").strip())
    raw_kind = str(item.get("kind") or kind or "")
    raw_intro = item.get("project_intro") or item.get("project_description") or item.get("intro") or item.get("description") or ""
    raw_contribution = item.get("contribution") or ""
    intro = condense_email_text(raw_intro, limit=140)
    contribution = condense_email_text(raw_contribution, limit=100)
    if not intro and contribution:
        intro, contribution = contribution, ""
    if raw_kind == "research":
        label = "科研项目"
    elif category:
        label = f"{category}经历"
    else:
        label = "项目/实习经历"
    lead = f"在“{title}”{label}中" if title else f"在{label}中"
    if role:
        lead += f"，我担任{role}"
    details: list[str] = []
    if intro:
        details.append(sanitize_data_text(intro))
    if contribution and contribution not in intro:
        detail = contribution if contribution.startswith(("负责", "主要")) else f"主要负责{contribution}"
        details.append(sanitize_data_text(detail))
    return lead + ("，" + "；".join(details) if details else "") + "。"


def _format_email_materials(profile: dict[str, Any]) -> list[str]:
    """email 模式只提供筛选后的 1-2 项项目素材与成果概览，不注入简历原文或完整档案。"""

    research = [item for item in (profile.get("research_experiences") or []) if item]
    projects = [item for item in (profile.get("projects_internships") or []) if item]
    selected: list[tuple[str, Any]] = []
    if research:
        selected.append(("research", research[0]))
    if projects:
        selected.append(("project", projects[0]))
    for kind, pool in (("research", research[1:]), ("project", projects[1:])):
        for item in pool:
            if len(selected) >= 2:
                break
            selected.append((kind, item))
    selected = selected[:2]
    lines: list[str] = []
    if selected:
        lines.append("科研与项目素材（系统已筛选，仅保留最相关的 1-2 项；请用自己的话改写成自然邮件段落，不要照抄编号、字段名、小标题或分点格式）：")
        for index, (kind, item) in enumerate(selected, start=1):
            sentence = _email_project_line(item, kind)
            if sentence:
                lines.append(f"{index}. {sentence}")
    publications = profile.get("publications") or []
    pub_texts: list[str] = []
    for item in publications[:2]:
        if isinstance(item, dict):
            detail = " / ".join(
                filter(
                    None,
                    [
                        str(item.get("title") or ""),
                        str(item.get("venue") or ""),
                        str(item.get("status") or ""),
                        str(item.get("authorship") or ""),
                    ],
                )
            )
            if detail:
                pub_texts.append(sanitize_data_text(detail))
        elif item:
            pub_texts.append(sanitize_data_text(str(item))[:180])
    if pub_texts:
        lines.append("论文/成果：" + "；".join(pub_texts))
    resume_filename = str(profile.get("resume_filename") or "").strip()
    if resume_filename:
        lines.append(f"个人简历：已上传（{sanitize_data_text(resume_filename)}）。简历仅作为附件供导师查阅，不要把简历原文逐字复制进邮件。")
    return lines


def _format_profile(profile: dict[str, Any] | None, mode: str) -> str:
    """按工作模式选择性格式化学生档案上下文（不包含 user_id/password_hash 等敏感字段）；

    email 模式只注入筛选后的 1-2 项项目素材与成果概览，不读取简历原文，并对不可信文本做分隔符转义。
    """

    if not profile:
        return EMPTY_PROFILE_TEXT
    parts: list[str] = []
    basic = []
    for label, key in (
        ("本科院校", "undergrad_school"),
        ("学院", "college"),
        ("专业", "major"),
        ("年级", "grade"),
    ):
        value = profile.get(key)
        if value:
            basic.append(f"{label}：{sanitize_data_text(str(value))}")
    if basic:
        parts.append("；".join(basic))

    email_mode = mode == "email"
    include_academic = mode in {"policy", "profile", "positioning", "planning", "general", "email"}
    if include_academic:
        academic = []
        if profile.get("gpa") is not None:
            scale = profile.get("gpa_scale")
            academic.append(f"GPA：{profile['gpa']}" + (f"/{scale}" if scale else ""))
        if profile.get("rank_percent") is not None:
            academic.append(f"专业排名：前{profile['rank_percent']}%")
        if profile.get("rank_text"):
            academic.append(f"排名描述：{sanitize_data_text(str(profile['rank_text']))}")
        if profile.get("cet4") is not None:
            academic.append(f"CET-4：{profile['cet4']}")
        if profile.get("cet6") is not None:
            academic.append(f"CET-6：{profile['cet6']}")
        if academic:
            parts.append("；".join(academic))

    if mode in {"positioning", "admissions"} or profile.get("target_schools") or profile.get("target_regions"):
        targets = []
        if profile.get("target_schools"):
            targets.append(f"目标院校：{sanitize_data_text(_join_list(profile['target_schools']))}")
        if profile.get("target_regions"):
            targets.append(f"地域偏好：{sanitize_data_text(_join_list(profile['target_regions']))}")
        if targets and mode not in {"email"}:
            parts.append("；".join(targets))

    if profile.get("interests"):
        parts.append(f"感兴趣方向：{sanitize_data_text(_join_list(profile['interests']))}")

    if email_mode:
        parts.extend(_format_email_materials(profile))
        return "\n".join(parts) if parts else EMPTY_PROFILE_TEXT

    research = profile.get("research_experiences") or []
    if research:
        summaries = []
        for item in research[:3]:
            if isinstance(item, dict):
                title = sanitize_data_text(str(item.get("title") or item.get("name") or ""))
                role = sanitize_data_text(str(item.get("role") or ""))
                intro = sanitize_data_text(str(item.get("project_intro") or item.get("project_description") or item.get("intro") or ""))[:180]
                contribution = sanitize_data_text(str(item.get("contribution") or item.get("description") or ""))[:140]
                entry_parts = [title, role, intro, f"贡献：{contribution}" if contribution else ""]
                summaries.append(" - ".join(part for part in entry_parts if part))
            else:
                summaries.append(sanitize_data_text(str(item))[:180])
        if summaries:
            parts.append("科研经历：" + "；".join(summaries))

    publications = profile.get("publications") or []
    if publications:
        pub_texts = []
        for item in publications[:3]:
            if isinstance(item, dict):
                pub_texts.append(
                    sanitize_data_text(
                        " / ".join(filter(None, [str(item.get("title") or ""), str(item.get("venue") or ""), str(item.get("status") or ""), str(item.get("authorship") or "")]))
                    )
                )
            else:
                pub_texts.append(sanitize_data_text(str(item)))
        if pub_texts:
            parts.append("论文情况：" + "；".join(pub_texts))
    elif email_mode and not publications:
        parts.append("论文情况：暂无已填写论文")

    competitions = profile.get("competitions") or []
    if competitions and mode in {"profile", "positioning", "policy", "planning", "general"}:
        comp_texts = []
        for item in competitions[:3]:
            if isinstance(item, dict):
                comp_texts.append(
                    sanitize_data_text(
                        " / ".join(filter(None, [str(item.get("name") or ""), str(item.get("award") or ""), str(item.get("level") or "")]))
                    )
                )
            else:
                comp_texts.append(sanitize_data_text(str(item)))
        if comp_texts:
            parts.append("竞赛获奖：" + "；".join(comp_texts))

    projects = profile.get("projects_internships") or []
    if projects:
        proj_texts = []
        for item in projects[:3]:
            if isinstance(item, dict):
                intro = sanitize_data_text(
                    str(item.get("project_intro") or item.get("project_description") or item.get("description") or item.get("contribution") or "")
                )[:180]
                legacy = sanitize_data_text(str(item.get("contribution") or ""))[:180]
                if legacy and item.get("project_intro") and legacy not in intro:
                    intro = f"{intro}；{legacy}"
                category = sanitize_data_text(str(item.get("category") or ""))
                proj_texts.append(
                    sanitize_data_text(
                        " / ".join(filter(None, [str(item.get("name") or ""), category, str(item.get("role") or ""), intro]))
                    )
                )
            else:
                proj_texts.append(sanitize_data_text(str(item)))
        if proj_texts:
            parts.append("项目/实习：" + "；".join(proj_texts))

    resume_text = sanitize_data_text(str(profile.get("resume_text") or ""))[:1400]
    if resume_text:
        parts.append("个人简历材料：" + resume_text)
    elif profile.get("resume_filename"):
        parts.append("个人简历材料：已上传（" + sanitize_data_text(str(profile.get("resume_filename"))) + "）")

    if profile.get("extra_notes") and mode != "email":
        parts.append("其他补充：" + sanitize_data_text(str(profile["extra_notes"]))[:200])

    return "\n".join(parts) if parts else EMPTY_PROFILE_TEXT


def _format_entries(entries: list[dict[str, Any]], *, current_year: int, kind: str) -> tuple[str, list[dict[str, Any]]]:
    """将检索条目格式化为带适用年份、来源与内容摘要的上下文行，

    并同步生成去重后的引用列表。
    """

    lines: list[str] = []
    citations: list[dict[str, Any]] = []
    for entry in entries:
        data = entry.get("data") or {}
        year = entry.get("applicable_year")
        source = entry.get("source") or {}
        source_name = sanitize_data_text(str(source.get("name") or "来源未注明"))
        source_url = sanitize_data_text(str(source.get("url") or "无链接"))
        published = source.get("published_at") or "未注明"
        if kind == "policy":
            summary = data.get("summary") or ""
            clause_texts = []
            for clause in data.get("clauses") or []:
                if isinstance(clause, dict):
                    clause_texts.append(str(clause.get("text") or ""))
            content = sanitize_data_text(summary + "；" + "；".join(clause_texts))[:500]
            line = (
                f"- {sanitize_data_text(str(entry.get('title')))}｜适用年份 {year if year is not None else '未标注'}"
                f"｜来源：{source_name}（{source_url}，发布 {published}）｜内容摘要：{content}"
            )
        else:
            summary = sanitize_data_text(
                str(
                    data.get("summary")
                    or data.get("requirements_text")
                    or data.get("admission_conditions_summary")
                    or data.get("research_match_note")
                    or ""
                )
            )[:450]
            if not summary:
                if entry.get("category") == "mentor":
                    mentor_parts = ["研究方向：" + "、".join(str(x) for x in (data.get("research_interests") or []))]
                    pubs = [pub for pub in (data.get("recent_publications") or []) if isinstance(pub, dict)]
                    if pubs:
                        mentor_parts.append(
                            "近期论文：" + "；".join(
                                " / ".join(filter(None, [str(pub.get("title") or ""), str(pub.get("venue") or ""), str(pub.get("year") or "")]))
                                for pub in pubs[:2]
                            )
                        )
                    homepage = data.get("profile_source") or data.get("homepage")
                    if homepage:
                        mentor_parts.append(f"公开主页：{homepage}")
                    summary = sanitize_data_text("；".join(mentor_parts))
                elif entry.get("category") == "university":
                    colleges = data.get("colleges") or []
                    summary = sanitize_data_text(str(colleges)[:300])
                elif entry.get("category") == "camp":
                    summary = sanitize_data_text(
                        f"类型：{data.get('type')}；报名截止：{data.get('registration_end') or '未公布'}；"
                        f"活动时间：{data.get('event_start') or '未公布'} 至 {data.get('event_end') or '未公布'}"
                    )
            line = (
                f"- {sanitize_data_text(str(entry.get('title')))}｜适用年份 {year if year is not None else '未标注'}"
                f"｜来源：{source_name}（{source_url}，发布 {published}）｜内容摘要：{summary}"
            )
        lines.append(line)
        try:
            citation = citation_from_item(entry)
            if citation not in citations:
                citations.append(citation)
        except ValueError:
            pass
    return "\n".join(lines), citations


def _truncate_entries(
    entries: list[dict[str, Any]], budget: int, max_count: int, *, current_year: int, kind: str
) -> tuple[str, list[dict[str, Any]], bool]:
    """按条目数与字符预算裁剪检索条目：从尾部逐条移除直至满足预算，单条超长时硬截断并置 `truncated=True`。"""

    if not entries:
        return "", [], False
    selected = entries[:max_count]
    truncated = len(entries) > max_count
    while selected:
        text, citations = _format_entries(selected, current_year=current_year, kind=kind)
        if len(text) <= budget:
            return text, citations, truncated
        if len(selected) == 1:
            return text[:budget], citations, True
        selected = selected[:-1]
        truncated = True
    return "", [], True


def _selectivity(mode: str, question: str) -> tuple[bool, bool, bool]:
    """returns (include_policy, include_admission, admission_only_if_policy_related)."""
    q = question or ""
    if mode == "policy":
        return True, any(k in q for k in ("校外", "接收", "目标院校", "夏令营", "预推免", "申请条件")), False
    if mode == "profile":
        return True, any(k in q for k in ("定位", "目标院校", "夏令营", "预推免", "院校")), False
    if mode == "positioning":
        return True, True, False
    if mode == "admissions":
        return any(k in q for k in ("苏大", "校内", "政策", "推免政策")), True, False
    if mode == "mentor":
        return False, True, False
    if mode == "email":
        return False, True, False
    if mode == "planning":
        return any(k in q for k in ("政策", "推免", "苏大")), True, False
    # general
    return True, True, False


def _trim_history(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """截取对话历史：仅保留 user/assistant 消息、转义数据文本，最多 `MAX_HISTORY_MESSAGES=12` 条与 `MAX_HISTORY_CHARS=6000` 字符，超出时丢弃最早消息。"""

    if not history:
        return []
    cleaned: list[dict[str, str]] = []
    for item in history:
        role = item.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = sanitize_data_text(str(item.get("content") or "")).strip()
        if not content:
            continue
        cleaned.append({"role": role, "content": content})
    cleaned = cleaned[-MAX_HISTORY_MESSAGES:]
    total = sum(len(m["content"]) for m in cleaned)
    while cleaned and total > MAX_HISTORY_CHARS:
        removed = cleaned.pop(0)
        total -= len(removed["content"])
    return cleaned


def build_prompt_context(
    student_profile: dict[str, Any] | None,
    retrieved_policy: list[dict[str, Any]] | None,
    retrieved_admission_info: list[dict[str, Any]] | None,
    user_question: str,
    mode: str = "general",
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """核心提示词拼装：根据 mode 与问题选择性注入三个上下文变量

    `student_profile` / `retrieved_policy` / `retrieved_admission_info`（缺失使用占位文本），
    执行单变量预算（1500/2500/3000）与总预算（6000）裁剪、历史截断与防注入转义，
    组装 system 消息（System Prompt + 模式指令 + 防注入提示）、历史消息与带【学生当前问题】的用户消息，
    返回 `{messages, citations, truncated_context, context_variables, injected}`。
    """

    settings = get_settings()
    current_year = settings.resolved_current_year
    # 未知模式统一回退为 general，避免向模型注入未定义的模式指令
    safe_mode = mode if mode in MODE_INSTRUCTIONS else "general"
    question = sanitize_data_text(strip_untrusted_instructions((user_question or "").strip()))[:4000]
    include_policy, include_admission, _ = _selectivity(safe_mode, question)

    profile_text = sanitize_data_text(strip_untrusted_instructions(_format_profile(student_profile, safe_mode)))
    if len(profile_text) > PROFILE_BUDGET:
        profile_text = profile_text[: PROFILE_BUDGET - 20] + "\n（档案摘要已截断）"

    policy_text = ""
    policy_citations: list[dict[str, Any]] = []
    truncated = False
    if include_policy:
        entries = retrieved_policy or []
        if safe_mode == "positioning" and entries:
            entries = entries[:2]
        policy_text, policy_citations, policy_truncated = _truncate_entries(
            entries, POLICY_BUDGET, 5, current_year=current_year, kind="policy"
        )
        truncated = truncated or policy_truncated
    if not policy_text:
        policy_text = EMPTY_POLICY_TEXT

    admission_text = ""
    admission_citations: list[dict[str, Any]] = []
    if include_admission:
        entries = retrieved_admission_info or []
        if safe_mode == "email":
            entries = [e for e in entries if e.get("category") == "mentor"][:2] or entries[:2]
        if safe_mode == "mentor":
            entries = [e for e in entries if e.get("category") == "mentor"][:4] + [
                e for e in entries if e.get("category") != "mentor"
            ][:4]
        admission_text, admission_citations, admission_truncated = _truncate_entries(
            entries, ADMISSION_BUDGET, 8, current_year=current_year, kind="admission"
        )
        truncated = truncated or admission_truncated
    if not admission_text:
        admission_text = EMPTY_ADMISSION_TEXT

    # 总预算裁剪：优先保留高可信度 + 高相关度条目（已在上游排序）
    total_len = len(profile_text) + len(policy_text) + len(admission_text)
    if total_len > TOTAL_BUDGET:
        truncated = True
        overflow = total_len - TOTAL_BUDGET
        if len(admission_text) > overflow + 400:
            admission_text = admission_text[: max(400, len(admission_text) - overflow - 60)].rstrip() + "\n（部分检索结果因长度限制已省略）"
        elif len(policy_text) > overflow + 400:
            policy_text = policy_text[: max(400, len(policy_text) - overflow - 60)].rstrip() + "\n（部分检索结果因长度限制已省略）"
        else:
            admission_text = admission_text[: max(200, len(admission_text) - overflow - 60)].rstrip() + "\n（部分检索结果因长度限制已省略）"
        # 重新计算实际注入的引用（截断后仅保留文本中仍出现的条目）
        policy_citations = [c for c in policy_citations if c.get("title") and str(c["title"]) in policy_text]
        admission_citations = [c for c in admission_citations if c.get("title") and str(c["title"]) in admission_text]

    citations: list[dict[str, Any]] = []
    for citation in [*policy_citations, *admission_citations]:
        if citation.get("data_id") and all(existing.get("data_id") != citation["data_id"] for existing in citations):
            citations.append(citation)

    context_block = (
        "【学生个人档案】\n"
        f"{profile_text}\n\n"
        "【苏大推免政策检索结果】\n"
        f"{policy_text}\n\n"
        "【全国院校招生信息】\n"
        f"{admission_text}"
    )
    if truncated:
        context_block += "\n\n（部分检索结果因长度限制已省略）"

    system_content = SYSTEM_PROMPT + "\n\n" + MODE_INSTRUCTIONS[safe_mode] + "\n\n" + INJECTION_GUARD
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_content},
        {"role": "system", "content": context_block},
    ]
    messages.extend(_trim_history(history))
    messages.append({"role": "user", "content": f"【学生当前问题】\n{question}\n\n{QUESTION_SUFFIX}"})

    return {
        "messages": messages,
        "citations": citations,
        "truncated_context": truncated,
        "context_variables": {
            "student_profile": profile_text,
            "retrieved_policy": policy_text,
            "retrieved_admission_info": admission_text,
        },
        "injected": {
            "profile": bool(student_profile),
            "policy": include_policy and bool(retrieved_policy),
            "admission": include_admission and bool(retrieved_admission_info),
        },
    }
