"""套磁邮件草稿生成服务：仅生成草稿，不提供发送能力。

模型未配置或上游失败时使用本地模板并附加中性本地整理前缀；
提供的导师不存在时返回 404；响应中的 warnings 提示缺失档案/论文/联系方式等，绝不自动发送邮件。
"""
from __future__ import annotations

import asyncio
import copy
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import ServiceRun
from app.knowledge.loader import get_loader
from app.knowledge.retrievers import search_mentors
from app.services import mentor_homepage_service, mentor_import_service, progress_service
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credential_service import validate_external_url
from app.services.email_text import condense_email_text, mentor_interest_terms, normalize_mentor_interests, tidy_email_body
from app.services.credibility import flags_from_citations, label_for
from app.services.narrative import extract_email_sections, generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile
from app.services.runtime_config_service import get_effective_settings as get_settings


def _url_match_key(url: Any) -> str:
    """将导师主页链接归一为 host + 去尾斜杠 path，用于知识库主页匹配。"""

    from urllib.parse import urlsplit

    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return raw.lower()
    path = (parsed.path or "/").rstrip("/") or "/"
    return f"{host}{path}"


def _mentor_homepage_urls(wrapped: dict[str, Any]) -> list[str]:
    data = wrapped.get("data") or {}
    source = wrapped.get("source") or {}
    return [str(url).strip() for url in (data.get("profile_source"), data.get("homepage"), source.get("url")) if str(url or "").strip()]


def _find_mentor(
    loader,
    mentor_id: str | None,
    mentor_name: str | None,
    school: str | None,
    db=None,
    mentor_homepage: str | None = None,
):
    """优先按编号/姓名/主页在知识库查找导师；仅在匹配不到时返回 None 或抛出 404。"""

    def _search(**kwargs):
        if db is not None:
            return mentor_import_service.search_mentors_merged(db, loader=loader, **kwargs)
        return search_mentors(loader=loader, **kwargs)

    if mentor_id:
        results = _search(mentor_id=mentor_id, limit=1)
        if not results:
            raise AppError(404, "mentor_not_found", "未找到该导师的公开信息，请检查导师编号或稍后重试")
        return results[0][0]

    results = _search(school=school, q=mentor_name, limit=50) if (school or mentor_name) else []
    if mentor_name:
        normalized_name = str(mentor_name).strip()
        for wrapped, _score in results:
            if str((wrapped.get("data") or {}).get("name") or "").strip() == normalized_name:
                return wrapped

    # 用户只填写主页链接时，也先尝试在知识库中匹配已收录的同一主页。
    homepage_key = _url_match_key(mentor_homepage)
    if homepage_key:
        all_results = _search(limit=10000)
        for wrapped, _score in all_results:
            if any(_url_match_key(url) == homepage_key for url in _mentor_homepage_urls(wrapped)):
                return wrapped

    if school and results:
        return results[0][0]
    return None


def _clean_text(value: Any, limit: int = 500) -> str:
    """将档案字段转为去首尾空白且限长的文本，空值返回空串。"""

    if value is None:
        return ""
    return str(value).strip()[:limit]


def _profile_project_items(profile: dict[str, Any] | None) -> list[dict[str, str]]:
    """从档案提取科研经历与项目/实习经历，保留项目介绍、贡献、角色与时间，供草稿真实引用。"""

    if not profile:
        return []
    items: list[dict[str, str]] = []
    for raw in (profile.get("research_experiences") or [])[:4]:
        if isinstance(raw, dict):
            title = _clean_text(raw.get("title") or raw.get("name"), 120)
            intro = _clean_text(
                raw.get("project_intro") or raw.get("project_description") or raw.get("intro"),
                500,
            )
            contribution = _clean_text(raw.get("contribution") or raw.get("description"), 500)
            role = _clean_text(raw.get("role"), 60)
            period = _clean_text(raw.get("period"), 60)
            if any((title, intro, contribution, role, period)):
                items.append(
                    {
                        "kind": "research",
                        "title": title,
                        "role": role,
                        "period": period,
                        "intro": intro,
                        "contribution": contribution,
                    }
                )
        elif raw:
            items.append({"kind": "research", "title": _clean_text(raw, 120), "role": "", "period": "", "intro": "", "contribution": ""})
    for raw in (profile.get("projects_internships") or [])[:4]:
        if isinstance(raw, dict):
            name = _clean_text(raw.get("name") or raw.get("title"), 120)
            intro = _clean_text(
                raw.get("project_intro") or raw.get("project_description") or raw.get("intro") or raw.get("description"),
                500,
            )
            # 旧版项目经历的工作内容并入项目介绍，不再作为独立字段展示或引用。
            legacy = _clean_text(raw.get("contribution"), 500)
            if legacy and legacy not in intro:
                intro = f"{intro}；{legacy}" if intro else legacy
            role = _clean_text(raw.get("role"), 60)
            period = _clean_text(raw.get("period"), 60)
            category = _clean_text(raw.get("category"), 30)
            if any((name, intro, role, period, category)):
                items.append(
                    {
                        "kind": "project",
                        "title": name,
                        "category": category,
                        "role": role,
                        "period": period,
                        "intro": intro,
                        "contribution": "",
                    }
                )
        elif raw:
            items.append({"kind": "project", "title": _clean_text(raw, 120), "category": "", "role": "", "period": "", "intro": "", "contribution": ""})
    return items


def _research_lines(profile: dict[str, Any] | None) -> list[str]:
    """从档案提取最多 4 条科研/项目经历，格式化为供本地模板和调试测试使用的要点行。"""

    lines: list[str] = []
    for item in _profile_project_items(profile):
        parts = [item.get("title") or "", item.get("category") or "", item.get("role") or "", item.get("period") or "", item.get("intro") or "", item.get("contribution") or ""]
        line = "；".join(part for part in parts if part)
        if line:
            lines.append(line)
    return lines


def _publication_summary(profile: dict[str, Any] | None) -> str:
    """从真实论文记录生成一句概览，不推测论文数量或录用结果。"""

    publications = (profile or {}).get("publications") or []
    parts: list[str] = []
    for raw in publications[:2]:
        if isinstance(raw, dict):
            title = _clean_text(raw.get("title"), 120)
            venue = _clean_text(raw.get("venue"), 80)
            status = _clean_text(raw.get("status"), 40)
            authorship = _clean_text(raw.get("authorship"), 40)
            if title:
                meta = "，".join(part for part in (venue, status, authorship) if part)
                detail = f"《{title}》" + (f"（{meta}）" if meta else "")
            else:
                detail = " / ".join(part for part in (venue, status, authorship) if part)
            if detail:
                parts.append(detail)
        elif raw:
            parts.append(_clean_text(raw, 180))
    return "；".join(parts)


def _school_subject_label(school: Any) -> str:
    """生成邮件标题中的院校标签：985/211 院校按公开层次补充括号标签。"""

    text = _clean_text(school, 128) or "（本科院校）"
    try:
        from app.services.admissions_service import SCHOOL_211_EXTRA, SCHOOL_985, base_school_name
    except Exception:  # noqa: BLE001
        return text
    base = base_school_name(text)
    if base in SCHOOL_985:
        return f"{text}(985)"
    if base in SCHOOL_211_EXTRA:
        return f"{text}(211)"
    return text


def _admission_year_label(profile: dict[str, Any] | None, current_year: int | None = None) -> str:
    """优先按入学年份推算推免年份；缺失时按当前年级相对当前年估算。"""

    profile = profile or {}
    year: int | None = None
    raw_enrollment = profile.get("enrollment_year")
    try:
        enrollment = int(raw_enrollment)
        if 2000 <= enrollment <= 2100:
            year = enrollment + 4
    except (TypeError, ValueError):
        year = None
    if year is None:
        grade = str(profile.get("grade") or "")
        offsets = (("大一", 3), ("大二", 2), ("大三", 1), ("大四", 0), ("已毕业", 0))
        offset = next((value for key, value in offsets if key in grade), None)
        if offset is not None:
            base_year = current_year or get_settings().resolved_current_year
            year = int(base_year) + offset
    return f"{year % 100:02d}推免" if year else "推免"


def _is_conference_publication(item: dict[str, Any]) -> bool:
    """根据公开记录的会议/期刊字段判断是否属于会议论文，无法判断时返回 False。"""

    text = " ".join(str(item.get(key) or "") for key in ("venue", "status", "title")).lower()
    hints = (
        "会议", "conference", "workshop", "symposium", "cvpr", "iccv", "eccv", "neurips", "icml", "iclr",
        "aaai", "ijcai", "acl", "emnlp", "naacl", "kdd", "sigmod", "vldb", "interspeech", "icassp", "wca", "yac",
    )
    return any(hint in text for hint in hints)


def _is_top_journal_publication(item: dict[str, Any]) -> bool:
    """仅当记录明确写出顶刊/一区/top 等标识时判断为顶刊，避免夸大。"""

    text = " ".join(str(item.get(key) or "") for key in ("venue", "status", "title")).lower()
    hints = ("顶刊", "top journal", "top期刊", "一区", "中科院1区", "sci一区", "nature", "science", "cell", "ccf-a")
    return any(hint in text for hint in hints)


def _publication_headline(profile: dict[str, Any] | None) -> str:
    """根据真实论文记录生成邮件标题中的成果概览，不虚构成熟状态或数量。"""

    items = [item for item in ((profile or {}).get("publications") or []) if isinstance(item, dict)]
    if not items:
        return ""
    published: list[dict[str, Any]] = []
    in_progress: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for item in items:
        status = str(item.get("status") or "").lower()
        if any(word in status for word in ("已发表", "已录用", "录用", "见刊", "出版", "published", "accepted", "camera-ready")):
            published.append(item)
        elif any(word in status for word in ("在投", "投稿", "审稿", "under review", "submitted", "revision", "返修")):
            in_progress.append(item)
        else:
            other.append(item)
    parts: list[str] = []
    if published:
        conferences = [item for item in published if _is_conference_publication(item)]
        if conferences and len(conferences) == len(published):
            parts.append(f"发表{len(conferences)}篇会议")
        else:
            parts.append(f"发表{len(published)}篇论文")
    if in_progress:
        top = [item for item in in_progress if _is_top_journal_publication(item)]
        if top and len(top) == len(in_progress):
            parts.append("一篇顶刊在投" if len(top) == 1 else f"{len(top)}篇顶刊在投")
        else:
            parts.append(f"{len(in_progress)}篇论文在投")
    if other:
        parts.append(f"{len(other)}篇论文")
    return ",".join(parts)


def _build_subject(
    profile: dict[str, Any] | None,
    applicant_name: str | None,
    *,
    language: str = "zh",
    current_year: int | None = None,
) -> str:
    """生成“27推免 苏州大学(211) 姓名 发表3篇会议,一篇顶刊在投”格式的标题。"""

    year_label = _admission_year_label(profile, current_year)
    school_label = _school_subject_label((profile or {}).get("undergrad_school"))
    name = _clean_text(applicant_name, 64) or "（学生姓名）"
    if language == "en":
        return " ".join(part for part in (year_label.replace("推免", " Recommendation"), school_label, name) if part)
    parts = [year_label, school_label, name]
    headline = _publication_headline(profile)
    if headline:
        parts.append(headline)
    return " ".join(parts)


def _applicant_full_name(profile_row: Any) -> str:
    """从当前用户档案读取姓名用于邮件标题；不读取或暴露其他用户信息。"""

    return _clean_text(getattr(profile_row, "full_name", None), 64) or "（学生姓名）"


def _student_profile_sentence(profile: dict[str, Any], language: str) -> str:
    """基于档案已有字段生成自然的自我介绍句；缺失字段不补造。"""

    school = _clean_text(profile.get("undergrad_school"), 120) or ("（本科院校）" if language == "zh" else "(undergraduate institution)")
    major = _clean_text(profile.get("major"), 120) or ("（本科专业）" if language == "zh" else "(major)")
    grade = _clean_text(profile.get("grade"), 40)
    rank = profile.get("rank_percent")
    rank_text = _clean_text(profile.get("rank_text"), 80)
    gpa = profile.get("gpa")
    gpa_scale = profile.get("gpa_scale")
    if language == "en":
        identity = f"{grade + ' ' if grade else ''}undergraduate student majoring in {major} at {school}"
        facts: list[str] = []
        if rank is not None:
            facts.append(f"ranking in the top {rank}% of my major")
        if rank_text:
            facts.append(f"ranking note: {rank_text}")
        if gpa is not None:
            facts.append(f"GPA {gpa}" + (f"/{gpa_scale}" if gpa_scale else ""))
        facts_text = (" Currently, I have " + "; ".join(facts) + ".") if facts else ""
        return f"I am a {identity}.{facts_text}"
    identity = f"{school}{major}{grade}本科生"
    facts: list[str] = []
    if rank is not None:
        facts.append(f"专业排名前{rank}%")
    if rank_text:
        facts.append(rank_text)
    if gpa is not None:
        facts.append(f"GPA {gpa}" + (f"/{gpa_scale}" if gpa_scale else ""))
    facts_text = ("目前" + "，".join(facts) + "。") if facts else ""
    return f"我是{identity}。{facts_text}"


def _interest_terms(interests: list[Any]) -> list[str]:
    """将导师研究方向拆成用于项目相关度排序的短词。"""

    return mentor_interest_terms(interests)


def _item_relevance(item: Any, terms: list[str]) -> int:
    if not terms:
        return 0
    if isinstance(item, dict):
        text = " ".join(str(item.get(key) or "") for key in ("title", "name", "project_intro", "project_description", "intro", "description", "contribution", "category", "role")).lower()
    else:
        text = str(item).lower()
    return sum(1 for term in terms if term and term in text)


def _select_email_items(items: list[Any], interests: list[Any], *, max_items: int) -> list[Any]:
    """只挑选少量最相关的经历，避免把所有项目堆进邮件正文。"""

    if not items:
        return []
    terms = _interest_terms(interests)
    ranked = sorted(enumerate(items), key=lambda pair: (-_item_relevance(pair[1], terms), pair[0]))
    return [item for _index, item in ranked[:max_items]]


def _email_profile_context(profile: dict[str, Any] | None, mentor_interests: list[Any]) -> dict[str, Any] | None:
    """模型上下文最多保留 2 段与导师方向最相关的科研/项目经历，避免把所有档案项目写进邮件。"""

    if not profile:
        return profile
    copied = dict(profile)
    research = list(profile.get("research_experiences") or [])
    projects = list(profile.get("projects_internships") or [])
    terms = _interest_terms(mentor_interests)
    ranked: list[tuple[int, int, int, int]] = []
    for bucket, items in ((0, research), (1, projects)):
        for index, item in enumerate(items):
            ranked.append((-_item_relevance(item, terms), bucket, index, index))
    ranked.sort()
    picked = ranked[:2]
    chosen_research = {row[2] for row in picked if row[1] == 0}
    chosen_projects = {row[2] for row in picked if row[1] == 1}
    copied["research_experiences"] = [item for index, item in enumerate(research) if index in chosen_research]
    copied["projects_internships"] = [item for index, item in enumerate(projects) if index in chosen_projects]
    # 简历原文可能包含与档案重复的长段落和字段标题，套磁邮件只使用筛选后的项目素材，不直接读取简历原文。
    copied.pop("resume_text", None)
    return copied


def _project_sentence(item: dict[str, str], language: str) -> str:
    """把单条科研/项目经历压缩成一句自然的邮件句子，只保留项目内容与本人工作。"""

    title = item.get("title") or ""
    category = item.get("category") or ""
    role = item.get("role") or ""
    raw_intro = item.get("intro") or ""
    raw_contribution = item.get("contribution") or ""
    if not any((title, raw_intro, raw_contribution)):
        return ""
    if language == "en":
        intro = condense_email_text(raw_intro, limit=180)
        contribution = condense_email_text(raw_contribution, limit=120)
        if item.get("kind") == "research":
            label = "research project"
        elif category == "实习":
            label = "internship"
        else:
            label = "project"
        quoted_title = f'"{title}" ' if title else ""
        lead = f"In the {quoted_title}{label}"
        if role:
            lead += f", I served as {role}"
        details: list[str] = []
        if intro:
            details.append(intro)
        if contribution and contribution not in intro:
            details.append(f"my main contribution was {contribution}")
        if not details:
            return lead + "."
        return (lead + ". " + "; ".join(details) + ".").strip()
    intro = condense_email_text(raw_intro, limit=90)
    contribution = condense_email_text(raw_contribution, limit=75)
    if not intro and contribution:
        intro, contribution = contribution, ""
    if item.get("kind") == "research":
        label = "科研项目"
    elif category:
        label = f"{category}经历"
    else:
        label = "项目/实习经历"
    lead = f"在{('“' + title + '”') if title else ''}{label}中"
    if role:
        lead += f"，我担任{role}"
    details: list[str] = []
    if intro:
        details.append(intro)
    if contribution and contribution not in intro:
        details.append(contribution if contribution.startswith(("负责", "主要")) else f"主要负责{contribution}")
    if not details:
        return lead + "。"
    return lead + "，" + "；".join(details) + "。"


def _mentor_interest_sentence(mentor_interests: list[str], publications: list[Any], language: str) -> str:
    """仅陈述导师公开方向和公开成果，不使用“与我的兴趣相符合”等空泛套话。"""

    interests = normalize_mentor_interests(mentor_interests, limit=4)
    pub = publications[0] if publications and isinstance(publications[0], dict) else None
    if language == "en":
        if interests:
            result = "From your public homepage, I learned that your research interests include " + ", ".join(interests) + "."
        else:
            result = "I learned about your research group from your public homepage."
        if pub and pub.get("title"):
            year = f" ({pub.get('year')})" if pub.get("year") else ""
            title = _clean_text(pub.get("title"), 160)
            result += f' I was particularly interested in your public work "{title}"{year}.'
        result += " I would be grateful for the opportunity to learn more about your group and graduate training."
        return result
    if interests:
        result = f"通过您的个人主页，我了解到您的研究方向包括{'、'.join(interests)}。"
    else:
        result = "通过您的个人主页，我对您的研究工作有了初步了解。"
    if pub and pub.get("title"):
        venue = _clean_text(pub.get("venue"), 80)
        year = _clean_text(pub.get("year"), 20)
        detail = "，".join(part for part in (venue, year) if part)
        result += f"其中，我关注了您公开的《{_clean_text(pub.get('title'), 160)}》" + (f"（{detail}）" if detail else "") + "。"
    result += "我希望有机会进一步了解您所在课题组的研究生培养与招生信息。"
    return result


def _salutation(name: str, language: str) -> str:
    """生成自然的中英文称呼；中文默认在姓名后补“老师”。"""

    if language == "en":
        return f"Dear Professor {name}," if name not in {"老师", "Professor"} else "Dear Professor,"
    if name == "老师":
        return "尊敬的老师："
    if any(name.endswith(suffix) for suffix in ("老师", "教授", "研究员", "博士", "院士")):
        return f"尊敬的{name}："
    return f"尊敬的{name}老师："


def _build_draft(
    *,
    language: str,
    tone: str,
    length: str,
    profile: dict[str, Any] | None,
    mentor: dict[str, Any] | None,
    focus: str | None,
    degraded_prefix: bool,
    applicant_name: str | None = None,
    current_year: int | None = None,
) -> tuple[str, str]:
    """本地模板生成中英文套磁邮件草稿：优先结合真实项目介绍、贡献与论文记录，

    不虚构经历，也不使用“导师研究方向与我的兴趣相符合”等空泛表述。
    """

    profile = profile or {}
    mentor_data = (mentor or {}).get("data") or {}
    name = _clean_text(mentor_data.get("name"), 80) or ("老师" if language == "zh" else "Professor")
    school = _clean_text(profile.get("undergrad_school"), 120) or ("（本科院校）" if language == "zh" else "(undergraduate institution)")
    major = _clean_text(profile.get("major"), 120) or ("（本科专业）" if language == "zh" else "(major)")
    mentor_interests = normalize_mentor_interests(list(mentor_data.get("research_interests") or []), limit=8)
    mentor_publications = [pub for pub in (mentor_data.get("recent_publications") or []) if isinstance(pub, dict)]
    project_items = _select_email_items(
        _profile_project_items(profile),
        mentor_interests,
        max_items=1 if length == "short" else 2,
    )
    project_sentences = [_project_sentence(item, language) for item in project_items if any(item.values())]
    project_sentences = [sentence for sentence in project_sentences if sentence][:2]
    publication_summary = _publication_summary(profile)
    language_en = language == "en"
    resume_text = _clean_text(profile.get("resume_text"), 2200)
    resume_sentence = ""
    if resume_text and not project_sentences:
        resume_sentence = "个人简历中还补充了相关课程、项目与能力信息，供您进一步了解我的背景。"
        if language_en:
            resume_sentence = "My attached resume provides additional details about my coursework, projects, and skills."
    intro = _student_profile_sentence(profile, language)
    mentor_sentence = _mentor_interest_sentence(mentor_interests, mentor_publications, language)
    focus_text = _clean_text(focus, 500)

    if language_en:
        subject = _build_subject(profile, applicant_name, language="en", current_year=current_year)
        greeting = _salutation(name, "en")
        intro_para = (
            intro
            + " I am writing to ask whether you plan to recruit graduate students in the upcoming admission cycle "
            "and whether I may learn more about your group's research and training."
        )
        if project_sentences:
            if len(project_sentences) == 1:
                project_para = "During my undergraduate studies, " + project_sentences[0]
            else:
                project_para = "During my undergraduate studies, " + project_sentences[0] + " In addition, " + project_sentences[1]
            if publication_summary:
                project_para += f" In terms of research output, {publication_summary}."
        elif publication_summary:
            project_para = f"My current publication record includes: {publication_summary}."
        else:
            project_para = ""
        focus_para = f"{focus_text}." if focus_text else ""
        closing = (
            "I have attached my CV for your reference. I would be very grateful for any guidance "
            "you may have, and I would be glad to learn more about your group's public application information. "
            "Thank you for your time and consideration."
        )
        sign = "Sincerely,\n(Your Name)\n" + f"{school} · {major}"
        if length == "short":
            parts = [greeting, intro_para, mentor_sentence, project_para, resume_sentence, closing, sign]
        elif length == "long":
            parts = [greeting, intro_para, project_para, resume_sentence, mentor_sentence, focus_para,
                     "I know that my current research experience is still developing, but I am eager to learn systematically and contribute to real projects under proper guidance.",
                     closing, sign]
        else:
            parts = [greeting, intro_para, project_para, resume_sentence, mentor_sentence, focus_para, closing, sign]
        body = "\n\n".join(part.strip() for part in parts if part and part.strip())
    else:
        subject = _build_subject(profile, applicant_name, language="zh", current_year=current_year)
        salutation = _salutation(name, "zh")
        intro_para = intro + "冒昧来信，希望了解您课题组的研究方向与研究生招生信息，并请教是否适合在您的指导下继续深造。"
        if tone == "concise":
            intro_para = intro + "冒昧来信，想咨询您课题组的研究方向与研究生招生信息。"
        project_para = ""
        if project_sentences:
            if len(project_sentences) == 1:
                project_para = "本科阶段，" + project_sentences[0]
            else:
                project_para = "本科阶段，" + project_sentences[0] + "此外，" + project_sentences[1]
            if publication_summary:
                project_para += f"相关成果方面，{publication_summary}。"
        elif publication_summary:
            project_para = f"相关成果方面，{publication_summary}。"
        focus_para = f"需要特别说明的是：{focus_text}。" if focus_text else ""
        closing = (
            "随信附上我的个人简历，供您参考。若您时间允许，非常期待能得到您的指点，"
            "也希望了解课题组公开的申请信息。感谢您在百忙之中阅读此信。"
        )
        sign = "此致\n敬礼！\n\n（学生姓名）\n" + f"{school} · {major}"
        if length == "short":
            parts = [salutation, intro_para, resume_sentence, mentor_sentence, closing, sign]
        elif length == "long":
            parts = [salutation, intro_para, project_para, resume_sentence, mentor_sentence, focus_para,
                     "我知道自己的研究积累仍在成长中，但我愿意在研究生阶段投入时间系统学习，并在真实项目中踏实积累。若能有机会进一步交流，我将非常珍惜。",
                     closing, sign]
        else:
            parts = [salutation, intro_para, project_para, resume_sentence, mentor_sentence, focus_para, closing, sign]
        body = "\n\n".join(part.strip() for part in parts if part and part.strip())
    # 邮件草稿正文不插入“以下内容基于本地知识库与规则整理”等内部降级提示；
    # 降级状态仍由响应 meta 保留，学生只看到可直接使用的邮件正文。
    return subject, body

def _mentor_knowledge_complete(mentor: dict[str, Any] | None) -> bool:
    """知识库已包含研究方向等公开信息时直接使用，不额外读取主页。"""

    data = (mentor or {}).get("data") or {}
    return bool(normalize_mentor_interests(data.get("research_interests") or [], limit=8))


async def draft_email(
    db: Session,
    user_id: str,
    *,
    mentor_id: str | None = None,
    mentor_name: str | None = None,
    school: str | None = None,
    mentor_homepage: str | None = None,
    mentor_college: str | None = None,
    mentor_research_interests: list[str] | None = None,
    language: str = "zh",
    tone: str = "formal",
    length: str = "medium",
    focus: str | None = None,
    custom_instructions: str | None = None,
) -> dict[str, Any]:
    """套磁邮件草稿服务：查找导师、生成缺失信息 warnings，调用模型或降级；

    模型成功时解析 Markdown 中的主题/正文，否则使用本地模板；回填引用、写作提示与导师信息，
    联动进度并落库；**仅生成草稿，不存在发送端点**。
    """

    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    profile = progress_service.attach_resume_to_profile(db, user_id, profile)
    applicant_name = _applicant_full_name(row)
    current_year = get_settings().resolved_current_year
    loader = get_loader()
    homepage = (mentor_homepage or "").strip() or None
    if homepage:
        homepage = validate_external_url(homepage, "mentor_homepage")
    college_input = (mentor_college or "").strip() or None
    user_interests = normalize_mentor_interests(list(mentor_research_interests or []), limit=8)
    mentor = _find_mentor(loader, mentor_id, mentor_name, school, db=db, mentor_homepage=homepage)
    record_origin = "knowledge" if mentor else None
    warnings: list[str] = []
    fetched_profile: dict[str, Any] | None = None
    homepage_fetch_attempted = False
    if mentor:
        # 仅在本次草稿的副本中合并用户补充字段，不修改知识库原始数据
        mentor = copy.deepcopy(mentor)
        mentor_data = mentor.setdefault("data", {})
        if college_input and not mentor_data.get("college"):
            mentor_data["college"] = college_input
        if user_interests:
            merged = list(mentor_data.get("research_interests") or [])
            for keyword in user_interests:
                if keyword not in merged:
                    merged.append(keyword)
            mentor_data["research_interests"] = merged
        if homepage:
            if mentor_data.get("profile_source") and mentor_data["profile_source"] != homepage:
                warnings.append("你填写的导师主页链接与知识库记录不同，本次草稿优先使用知识库已收录的主页信息，请核对链接。")
            elif not mentor_data.get("profile_source"):
                mentor_data["profile_source"] = homepage
        if college_input or user_interests:
            warnings.append("你补充的导师学院或研究方向仅用于本次草稿生成，未写入知识库。")
    elif mentor_id:
        # mentor_id 不存在时 _find_mentor 已抛出 404
        pass
    elif mentor_name or homepage or user_interests or college_input:
        display_name = (mentor_name or "").strip() or "导师（未填写姓名）"
        mentor = {
            "id": None,
            "title": display_name,
            "category": "mentor",
            "credibility": "ai_suggestion",
            "credibility_label": "【AI分析建议】",
            "credibility_note": "导师信息由用户填写，未经知识库/官网核验",
            "source": {"name": "用户填写（未核验）", "url": homepage or ""},
            "data": {
                "id": None,
                "name": display_name,
                "school": school,
                "college": college_input,
                "research_interests": user_interests,
                "profile_source": homepage,
                "recent_publications": [],
                "public_contact": None,
                "recruitment_info": None,
                "record_origin": "user_input",
            },
        }
        record_origin = "user_input"

    # 知识库优先：只有知识库缺少研究方向时才读取导师主页（优先用户填写链接，否则知识库主页）。
    mentor_data = (mentor or {}).get("data") or {}
    if mentor and not _mentor_knowledge_complete(mentor):
        fetch_url = homepage or mentor_data.get("profile_source")
        if fetch_url:
            from app.services.mentor_sync.targets import host_allowed, official_hosts

            settings = get_settings()
            if host_allowed(fetch_url, official_hosts(settings)):
                homepage_fetch_attempted = True
                fetched_profile = await asyncio.to_thread(
                    mentor_homepage_service.fetch_homepage_profile,
                    fetch_url,
                    expected_name=mentor_name or mentor_data.get("name"),
                    settings=settings,
                )
                if fetched_profile:
                    fetched_interests = normalize_mentor_interests(fetched_profile.get("research_interests") or [], limit=8)
                    fetched_title = _clean_text(fetched_profile.get("title"), 120)
                    fetched_contact = _clean_text(fetched_profile.get("public_contact"), 120)
                    fetched_bio = _clean_text(fetched_profile.get("bio") or fetched_profile.get("evidence_excerpt"), 400)
                    if fetched_interests and not normalize_mentor_interests(mentor_data.get("research_interests") or [], limit=8):
                        mentor_data["research_interests"] = fetched_interests
                    if fetched_title and not mentor_data.get("title"):
                        mentor_data["title"] = fetched_title
                    if fetched_contact and not mentor_data.get("public_contact"):
                        mentor_data["public_contact"] = fetched_contact
                    if fetched_bio and not mentor_data.get("summary"):
                        mentor_data["summary"] = fetched_bio
                    if fetched_profile.get("llm_used"):
                        warnings.append("知识库缺少该导师研究方向，系统已读取其官方主页，并在规则解析不足时使用大模型辅助摘要；生成内容仅供本次草稿参考，请发送前核对。")
                    else:
                        warnings.append("知识库缺少该导师研究方向，系统已尝试从官方主页只读提取公开信息；生成内容仅供本次草稿参考，请发送前核对。")
            else:
                warnings.append("你填写的导师主页不在官方域名白名单内，系统未抓取页面内容，请自行核对链接与导师研究方向。")
    mentor_wrapped_entries = [mentor] if mentor else []

    if not mentor:
        warnings.append("尚未选择目标导师，当前草稿未引用具体导师信息，可先在“寻找目标导师”中选择导师。")
    if record_origin == "user_input":
        if fetched_profile:
            warnings.append("知识库未匹配到该导师，草稿结合你填写的信息与导师主页公开信息生成，请核对导师信息。")
        else:
            warnings.append("知识库未匹配到该导师，草稿仅依据你填写的姓名、主页与研究方向生成，请核对导师信息。")
    if homepage and not homepage_fetch_attempted:
        if not any("官方域名白名单" in warning for warning in warnings):
            warnings.append("导师主页链接来自用户填写，系统未抓取页面内容，请自行核对链接与导师研究方向。")
    elif homepage_fetch_attempted and not fetched_profile:
        warnings.append("未能从导师主页提取到公开信息（可能因页面无法访问、需要登录或为动态渲染），草稿仅依据知识库与已填写信息生成。")
    if not profile:
        warnings.append("尚未填写个人档案，邮件内容暂未结合个人经历。")
    elif not (profile.get("research_experiences") or profile.get("projects_internships") or profile.get("publications")):
        warnings.append("个人档案尚未填写科研、项目或论文经历，可在完善档案后重新生成。")
    if mentor:
        mentor_data = mentor.get("data") or {}
        if not mentor_data.get("recent_publications"):
            warnings.append("该导师近期公开论文暂未收录，正文未引用具体论文。")
        if not mentor_data.get("public_contact"):
            warnings.append("该导师公开联系方式暂未收录。")
        if not mentor_data.get("recruitment_info"):
            warnings.append("该导师公开招生信息暂未收录。")

    question = " ".join(filter(None, [
        "请根据学生真实科研经历和导师公开研究方向/论文，生成套磁邮件草稿（仅草稿，不自动发送）。",
        f"语言：{language}；语气：{tone}；长度：{length}。",
        f"导师研究方向：{'、'.join(user_interests)}" if user_interests else "",
        f"导师主页：{homepage}" if homepage else "",
        f"重点：{focus}" if focus else "",
        f"补充要求：{custom_instructions}" if custom_instructions else "",
    ]))
    mentor_research = normalize_mentor_interests(list(((mentor or {}).get("data") or {}).get("research_interests") or user_interests), limit=8)
    email_profile = _email_profile_context(profile, mentor_research)
    result, ctx = await generate_narrative(
        mode="email",
        question=question,
        profile=email_profile,
        policy_entries=[],
        admission_entries=mentor_wrapped_entries,
        extra_metadata={
            "mentor_name": mentor_name or ((mentor or {}).get("data") or {}).get("name"),
            "mentor_research_interests": user_interests,
            "mentor_homepage": homepage,
            "mentor_college": college_input,
        },
    )

    subject: str | None = None
    body: str | None = None
    # 仅当模型调用成功时尝试解析 Markdown 主题/正文；未配置模型（降级）或解析缺失时回退本地模板
    if not result.degraded:
        subject, body = extract_email_sections(result.content)
        if body:
            body = tidy_email_body(body)
    if not subject or not body:
        subject, body = _build_draft(
            language=language,
            tone=tone,
            length=length,
            profile=profile,
            mentor=mentor,
            focus=focus,
            degraded_prefix=result.degraded,
            applicant_name=applicant_name,
            current_year=current_year,
        )
    # 无论模型是否成功返回标题，最终标题统一采用可核对的个人档案格式。
    subject = _build_subject(profile, applicant_name, language=language, current_year=current_year)

    citations = ctx["citations"]
    cited_publications: list[dict[str, Any]] = []
    if mentor:
        for pub in (mentor.get("data") or {}).get("recent_publications") or []:
            if isinstance(pub, dict):
                cited_publications.append(pub)

    tips = [
        "发送前请核对导师姓名、学校与研究方向，并替换邮件中的占位信息（姓名、联系方式等）。",
        "只引用自己真实参与过的科研/项目经历，避免夸大或虚构论文与成果。",
        "附件建议使用 PDF 版个人简历与成绩单，命名清晰。",
        "建议一次只联系一位导师，并尊重导师的回复节奏；系统不会自动发送任何邮件。",
    ]
    if language == "en":
        tips.append("English draft: please double-check grammar and the professor's preferred title before sending.")
    if tone == "concise":
        tips.append("当前为简洁语气，可在正文中保留最核心的 1-2 段经历。")

    credibility_flags = flags_from_citations(
        citations,
        ["ai_suggestion"] + (["missing_info"] if (not mentor or warnings) else []),
    )
    if not citations and mentor:
        # 保证导师条目仍被引用（如选择性注入导致）
        from app.services.credibility import citation_from_item

        citations = [citation_from_item(mentor, category="mentor")]
        credibility_flags = flags_from_citations(citations, credibility_flags)

    meta = meta_from_result(
        result,
        truncated_context=ctx["truncated_context"],
        credibility_adjusted=False,
    )

    response: dict[str, Any] = {
        "subject": subject,
        "body": body,
        "language": language,
        "tone": tone,
        "length": length,
        "mentor": {
            "id": (mentor.get("data") or {}).get("id") if mentor else None,
            "name": (mentor.get("data") or {}).get("name") if mentor else mentor_name,
            "school": (mentor.get("data") or {}).get("school") if mentor else school,
            "college": (mentor.get("data") or {}).get("college") if mentor else college_input,
            "homepage": (mentor.get("data") or {}).get("profile_source") if mentor else homepage,
            "profile_source": (mentor.get("data") or {}).get("profile_source") if mentor else homepage,
            "source": (mentor or {}).get("source"),
            "record_origin": record_origin or "none",
            "profile_fetched": bool(fetched_profile),
            "profile_fetched_url": (fetched_profile or {}).get("fetched_url"),
            "profile_fetch_llm_used": bool((fetched_profile or {}).get("llm_used")),
            "credibility_label": (mentor or {}).get("credibility_label"),
            "research_interests": (mentor.get("data") or {}).get("research_interests") if mentor else None,
            "public_contact": (mentor.get("data") or {}).get("public_contact") if mentor else None,
        },
        "tips": tips,
        "warnings": warnings,
        "cited_mentor_publications": cited_publications,
        "citations": citations,
        "credibility_flags": credibility_flags,
        "meta": meta,
    }

    progress_service.advance_progress(db, user_id, "mentor_contact", "in_progress", "已生成套磁邮件草稿（仅草稿，未发送）")
    draft_id = save_service_run(
        db,
        user_id,
        "email_draft",
        {
            "mentor_id": mentor_id, "mentor_name": mentor_name, "school": school,
            "mentor_homepage": homepage, "mentor_college": college_input,
            "mentor_research_interests": user_interests,
            "language": language, "tone": tone, "length": length, "focus": focus,
        },
        response,
    )
    response["draft_id"] = draft_id
    return response


def list_email_drafts(db: Session, user_id: str, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """列出当前用户已保存的套磁邮件草稿，用于导师套磁辅导页面的历史记录。

    仅按 user_id 查询 `service_runs`，不返回其他用户记录；旧数据中的内部降级前缀会在展示时剥离。
    """

    total = int(
        db.scalar(
            select(func.count())
            .select_from(ServiceRun)
            .where(ServiceRun.user_id == user_id, ServiceRun.service == "email_draft")
        )
        or 0
    )
    rows = db.scalars(
        select(ServiceRun)
        .where(ServiceRun.user_id == user_id, ServiceRun.service == "email_draft")
        .order_by(ServiceRun.created_at.desc(), ServiceRun.id.desc())
        .limit(max(1, min(limit, 50)))
        .offset(max(0, offset))
    ).all()
    items: list[dict[str, Any]] = []
    for row in rows:
        response = row.response if isinstance(row.response, dict) else {}
        body = str(response.get("body") or "")
        for prefix in (
            "以下内容基于本地知识库与规则整理。\n\n",
            "以下内容基于本地知识库与规则整理。\r\n\r\n",
            "以下内容基于本地知识库与规则整理。\n",
            "以下内容基于本地知识库与规则整理。",
        ):
            if body.startswith(prefix):
                body = body[len(prefix):].lstrip()
                break
        items.append(
            {
                "id": row.id,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "subject": str(response.get("subject") or ""),
                "body": body,
                "language": response.get("language") or "zh",
                "tone": response.get("tone") or "formal",
                "length": response.get("length") or "medium",
                "mentor": response.get("mentor") or {},
                "tips": response.get("tips") or [],
                "warnings": response.get("warnings") or [],
                "cited_mentor_publications": response.get("cited_mentor_publications") or [],
                "citations": response.get("citations") or [],
                "meta": response.get("meta") or {},
            }
        )
    return {"items": items, "total": total}
