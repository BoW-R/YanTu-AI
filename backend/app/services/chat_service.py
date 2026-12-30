"""统一对话服务：会话隔离、检索、结构化服务编排、三变量上下文、LLM 调用/降级、引用回填与落库。

数据隔离：会话归属按 `conversation.user_id == user.id` 校验，跨用户一律 404；
历史与档案只读取当前用户数据。模型未配置或上游失败时保持 HTTP 200，由本地降级层返回本地知识库生成结果，
并通过 meta.degraded / provider / fallback_reason / notice 明确告知前端展示降级横幅。

客户端服务编排：Chat 页面在 `context.use_client_services=true` 时，A–G 工作模式会直接调用与客户端页面相同的
结构化服务（政策分析、背景评估、院校定位、招生名录检索、导师匹配、套磁邮件草稿、长期规划），
返回统一内容、引用、meta 与可跳转到完整页面的 actions；未传该标志的旧 API 调用保持原有检索/对话链路兼容。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Conversation, Message, User
from app.knowledge.loader import get_loader
from app.knowledge.retrievers import retrieve_admission_info, retrieve_policies
from app.llm.base import LLMMessage, LLMRequest
from app.llm.factory import complete_with_fallback
from app.prompt_builder import build_prompt_context
from app.services import (
    admissions_service,
    email_service,
    mentor_service,
    planning_service,
    policy_service,
    positioning_service,
    profile_assess_service,
    progress_service,
)
from app.services import chat_security
from app.services.common import meta_from_result, profile_to_dict
from app.services.credibility import flags_from_citations
from app.services.narrative import detect_school
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile
from app.services.runtime_config_service import get_effective_settings as get_settings

VALID_MODES = {"general", "policy", "profile", "positioning", "admissions", "mentor", "email", "planning"}

# 与客户端页面一一对应的核心服务编排配置。这里只负责路由/展示元数据，具体业务仍由各 service 负责。
CLIENT_SERVICE_ROUTES: dict[str, dict[str, str]] = {
    "policy": {"service": "policy_analysis", "route": "/policy", "label": "打开苏大政策咨询"},
    "profile": {"service": "profile_assess", "route": "/profile", "label": "打开个人背景档案"},
    "positioning": {"service": "positioning", "route": "/positioning", "label": "查看完整院校定位"},
    "admissions": {"service": "admissions_search", "route": "/admissions", "label": "打开夏令营/预推免查询"},
    "mentor": {"service": "mentor_match", "route": "/mentors", "label": "查看导师匹配结果"},
    "email": {"service": "email_draft", "route": "/email", "label": "打开套磁邮件辅导"},
    "planning": {"service": "planning", "route": "/progress", "label": "查看保研进度与规划"},
}


def infer_mode(message: str, requested: str) -> str:
    """当请求模式为 general 时按问题关键词推断更具体的模式（套磁/导师/夏令营/定位/政策/规划/评估），

    非 general 模式保持用户所选；不改变显式模式语义。
    """

    if requested != "general":
        return requested
    text = message or ""
    if any(k in text for k in ("套磁", "邮件")):
        return "email"
    if any(k in text for k in ("导师",)):
        return "mentor"
    if any(k in text for k in ("夏令营", "预推免", "开放日")):
        return "admissions"
    if any(k in text for k in ("定位", "冲刺", "匹配院校", "拓展院校", "推荐院校", "哪些学校")):
        return "positioning"
    if any(k in text for k in ("政策", "推免细则", "推免条件", "学院细则")):
        return "policy"
    if any(k in text for k in ("规划", "时间表", "如何提升", "提升科研")):
        return "planning"
    if any(k in text for k in ("评估", "竞争力", "背景")):
        return "profile"
    return "general"


def _iso(dt: datetime | None) -> str | None:
    """将 datetime 规范化为 ISO 字符串（无时区按 UTC 处理），空值返回 None。"""

    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _clean(value: Any, max_length: int = 200) -> str | None:
    """清洗请求中的自由文本参数，空值返回 None。"""

    if value is None:
        return None
    text = str(value).strip()
    return text[:max_length] if text else None


def _string_list(value: Any, *, max_items: int = 20, max_length: int = 100) -> list[str]:
    """将 filters 中的列表/逗号分隔字符串转为去重且限长的字符串列表。"""

    raw: list[Any]
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    elif isinstance(value, str):
        raw = re.split(r"[,，、;；\n]+", value)
    else:
        raw = []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = _clean(item, max_length=max_length)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
        if len(result) >= max_items:
            break
    return result


def _int_in_range(value: Any, low: int, high: int) -> int | None:
    """将请求参数解析为指定范围内整数，非法值返回 None。"""

    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if low <= parsed <= high else None


def _truthy(value: Any) -> bool:
    """识别布尔/字符串形式的开关，避免前端或 API 调用方传 1/true 被静默忽略。"""

    return value is True or str(value).strip().lower() in {"1", "true", "yes", "on"}


def _client_service_action(mode: str) -> dict[str, Any]:
    """构造对话响应中的页面动作，前端据此展示“打开完整页面”按钮。"""

    config = CLIENT_SERVICE_ROUTES[mode]
    return {
        "kind": f"open_{mode}",
        "service": config["service"],
        "route": config["route"],
        "label": config["label"],
    }


def _admission_type(filters: dict[str, Any], text: str) -> str | None:
    """解析招生类型过滤条件；未显式指定时按用户问题中的关键词判断。"""

    explicit = filters.get("type")
    if explicit in {"camp", "pre_recommend", "general"}:
        return str(explicit)
    if "预推免" in text:
        return "pre_recommend"
    if "夏令营" in text or "开放日" in text:
        return "camp"
    return None


def _with_action(meta: dict[str, Any] | None, mode: str, service: str) -> dict[str, Any]:
    """把可审计的服务调用信息和页面动作合并到服务 meta 的副本中。"""

    merged = dict(meta or {})
    action = _client_service_action(mode)
    merged["actions"] = [action]
    merged["client_service"] = {"service": service, "mode": mode, "called": True}
    return merged


async def _run_client_service(
    db: Session,
    user_id: str,
    *,
    mode: str,
    text: str,
    filters: dict[str, Any],
    context: dict[str, Any],
    profile: dict[str, Any] | None,
    loader: Any,
) -> dict[str, Any]:
    """按工作模式调用客户端同源结构化服务，返回对话层可直接消费的统一结果。

    这里不自行检索或编造数据：每个分支都委托给 `/api/services/*` 背后的同一 service，
    因此对话与独立页面在数据范围、降级策略、引用与 meta 上保持一致。
    """

    college = _clean(filters.get("college"), 128) or _clean((profile or {}).get("college"), 128)
    year = _int_in_range(filters.get("year"), 2015, 2100)
    school = _clean(filters.get("school"), 128) or detect_school(text, loader)
    if not school and profile and profile.get("target_schools"):
        school = _clean(profile["target_schools"][0], 128)
    interests = _string_list(filters.get("research_interests")) or _string_list((profile or {}).get("interests"))

    if mode == "policy":
        result = await policy_service.analyze_policy(
            db, user_id, college=college, policy_year=year, question=text
        )
        content = str(result.get("answer") or "")
        structured = {
            "matched_policies": result.get("matched_policies") or [],
            "conditions": result.get("conditions") or [],
            "missing_data": result.get("missing_data") or [],
        }
    elif mode == "profile":
        result = await profile_assess_service.assess_profile(db, user_id, message=text)
        assessment = result.get("assessment") or {}
        content = str(assessment.get("narrative") or "")
        structured = {
            "assessment": {
                "dimensions": assessment.get("dimensions") or {},
                "strengths": assessment.get("strengths") or [],
                "gaps": assessment.get("gaps") or [],
                "recommendations": assessment.get("recommendations") or [],
                "next_actions": assessment.get("next_actions") or [],
            },
            "recommended_mode": result.get("recommended_mode"),
        }
    elif mode == "positioning":
        preferred = _string_list(filters.get("preferred_schools"), max_items=10, max_length=128)
        regions = _string_list(filters.get("target_region"), max_items=10, max_length=64)
        limit = _int_in_range(filters.get("limit"), 1, 20) or 6
        result = await positioning_service.position_schools(
            db,
            user_id,
            target_region=regions or None,
            research_interests=interests or None,
            preferred_schools=preferred or None,
            limit=limit,
        )
        content = str(result.get("narrative") or "")
        structured = {
            "groups": result.get("groups") or {},
            "criteria_note": result.get("criteria_note") or "",
            "profile_factors": result.get("profile_factors") or {},
        }
    elif mode == "admissions":
        limit = _int_in_range(filters.get("limit"), 1, 50) or 20
        deadline_after = _clean(filters.get("deadline_after"), 32)
        result = await admissions_service.search_admissions(
            db,
            user_id,
            type=_admission_type(filters, text),
            school=school,
            college=_clean(filters.get("college"), 128),
            major=_clean(filters.get("major"), 128) or _clean((profile or {}).get("major"), 128),
            year=year,
            keyword=_clean(filters.get("keyword"), 200),
            deadline_after=deadline_after,
            limit=limit,
        )
        content = str(result.get("narrative") or "")
        structured = {
            "items": result.get("items") or [],
            "notices": result.get("notices") or [],
        }
    elif mode == "mentor":
        limit = _int_in_range(filters.get("limit"), 1, 20) or 5
        mentor_id = _clean(filters.get("mentor_id"), 64) or _clean(context.get("mentor_id"), 64)
        result = await mentor_service.match_mentors(
            db,
            user_id,
            school=school,
            college=college,
            research_interests=interests or None,
            mentor_id=mentor_id,
            limit=limit,
        )
        content = str(result.get("narrative") or "")
        structured = {"matches": result.get("matches") or []}
    elif mode == "email":
        mentor_id = _clean(filters.get("mentor_id"), 64) or _clean(context.get("mentor_id"), 64)
        mentor_name = _clean(filters.get("mentor_name"), 64) or _clean(context.get("mentor_name"), 64)
        language = filters.get("language") if filters.get("language") in {"zh", "en"} else "zh"
        tone = filters.get("tone") if filters.get("tone") in {"formal", "natural", "concise"} else "formal"
        length = filters.get("length") if filters.get("length") in {"short", "medium", "long"} else "medium"
        result = await email_service.draft_email(
            db,
            user_id,
            mentor_id=mentor_id,
            mentor_name=mentor_name,
            school=school,
            mentor_homepage=_clean(filters.get("mentor_homepage"), 500),
            mentor_college=college,
            mentor_research_interests=interests or None,
            language=language,
            tone=tone,
            length=length,
            focus=_clean(filters.get("focus"), 1000),
            custom_instructions=_clean(filters.get("custom_instructions"), 2000),
        )
        subject = str(result.get("subject") or "").strip()
        body = str(result.get("body") or "").strip()
        content = f"## 邮件主题\n\n{subject}\n\n## 邮件正文\n\n{body}"
        warnings = result.get("warnings") or []
        if warnings:
            content += "\n\n### 注意事项\n" + "\n".join(f"- {warning}" for warning in warnings)
        structured = {
            "subject": subject,
            "body": body,
            "warnings": warnings,
            "mentor": result.get("mentor") or {},
            "cited_mentor_publications": result.get("cited_mentor_publications") or [],
        }
    elif mode == "planning":
        horizon = filters.get("horizon") if filters.get("horizon") in {"current_semester", "one_year", "full_undergrad"} else "one_year"
        result = await planning_service.build_planning(db, user_id, horizon=horizon, message=text)
        content = str(result.get("narrative") or "")
        structured = {"stages": result.get("stages") or []}
    else:
        raise AppError(422, "unsupported_service_mode", "当前工作模式不支持客户端服务编排")

    if not content.strip():
        content = "服务已完成检索，但暂未生成可展示的说明，请打开对应功能页查看完整结果。"
    citations = list(result.get("citations") or [])
    credibility_flags = list(result.get("credibility_flags") or flags_from_citations(citations, ["ai_suggestion"]))
    meta = _with_action(result.get("meta") or {}, mode, CLIENT_SERVICE_ROUTES[mode]["service"])
    return {
        "content": content,
        "citations": citations,
        "credibility_flags": credibility_flags,
        "meta": meta,
        "action": _client_service_action(mode),
        "structured": structured,
    }


async def handle_chat(
    db: Session,
    user: User,
    *,
    conversation_id: str | None,
    mode: str,
    message: str,
    filters: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一对话主流程：

    1. 校验消息非空，按 `user.id` 新建或校验会话归属（越权 404）；
    2. 仅读取当前会话当前用户的历史消息；
    3. Chat 页面传入 `context.use_client_services=true` 时，按模式委托给客户端同源结构化服务；
       其他 API 调用保持原有“检索 + 三变量上下文”链路；
    4. 未走结构化服务时，调用 `build_prompt_context` 注入三上下文变量并拼装提示词；
    5. 调用 `complete_with_fallback`（未配置/失败自动降级），后处理概率与可信度标记；
    6. 回填 citations/credibility_flags/meta/actions 并将用户与助手消息落库；
    7. 按模式联动保研进度（只升不降）。返回消息与 meta。
    """

    settings = get_settings()
    filters = filters or {}
    context = context or {}
    text = message.strip()
    if not text:
        raise AppError(422, "empty_message", "消息内容不能为空")

    # 会话归属校验先于安全拦截：不存在或属于其他用户统一返回 404，避免越权探测。
    if conversation_id:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user.id:
            raise AppError(404, "conversation_not_found", "未找到该会话")
    else:
        conversation = None

    # 安全护栏：在会话检索、上下文注入与模型调用之前拦截凭证/内部架构探测和提示注入。
    security = chat_security.input_security_check(text)
    if security["blocked"]:
        blocked_meta = {
            "degraded": True,
            "provider": "security_guard",
            "fallback_reason": security["reason_code"],
            "notice": "已拦截涉及系统凭证、内部架构或提示词注入的请求。",
            "security_blocked": True,
            "security_reason": security["reason_code"],
            "citations": [],
        }
        return {
            "conversation_id": conversation_id,
            "user_message": {
                "id": None,
                "role": "user",
                "content": text,
                "created_at": _iso(datetime.now(timezone.utc)),
            },
            "assistant_message": {
                "id": None,
                "role": "assistant",
                "content": chat_security.refusal_response(security["reason"]),
                "mode": mode if mode in VALID_MODES else "general",
                "citations": [],
                "credibility_flags": [],
                "meta": blocked_meta,
                "actions": [],
                "created_at": _iso(datetime.now(timezone.utc)),
            },
            "meta": blocked_meta,
            "actions": [],
        }

    # 未指定会话时，在通过安全拦截后再创建新会话。
    if conversation is None:
        conversation = Conversation(
            user_id=user.id,
            title=(text[:40] + ("…" if len(text) > 40 else "")),
            mode=mode if mode in VALID_MODES else "general",
        )
        db.add(conversation)
        db.flush()

    # 仅取最近 100 条消息再按时间正序还原；_trim_history 最多保留 12 条/6000 字符，结果与全量查询一致
    recent_rows = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id, Message.user_id == user.id)
        .order_by(Message.created_at.desc())
        .limit(100)
    ).all()
    history_rows = list(reversed(recent_rows))
    history = [
        {"role": row.role, "content": row.content}
        for row in history_rows
        if row.role in {"user", "assistant"}
        and not (isinstance(row.meta, dict) and row.meta.get("security_blocked"))
    ]

    effective_mode = infer_mode(text, mode) if mode in VALID_MODES else "general"
    profile = profile_to_dict(get_profile(db, user.id))
    profile = progress_service.attach_resume_to_profile(db, user.id, profile)
    loader = get_loader()

    # Chat 页面默认开启真实客户端服务编排；旧 API 客户端不传该标志时保持原有行为兼容。
    client_service_result: dict[str, Any] | None = None
    if _truthy(context.get("use_client_services")) and effective_mode in CLIENT_SERVICE_ROUTES:
        client_service_result = await _run_client_service(
            db,
            user.id,
            mode=effective_mode,
            text=text,
            filters=filters,
            context=context,
            profile=profile,
            loader=loader,
        )

    if client_service_result is not None:
        content = client_service_result["content"]
        citations = client_service_result["citations"]
        credibility_flags = client_service_result["credibility_flags"]
        meta = dict(client_service_result["meta"])
        actions = [client_service_result["action"]]
        content, security_redacted = chat_security.sanitize_model_output(content, user_question=text)
        if security_redacted:
            meta["security_sanitized"] = True
    else:
        college = filters.get("college") or (profile or {}).get("college")
        year = filters.get("year") if isinstance(filters.get("year"), int) else None
        school = filters.get("school") or detect_school(text, loader)
        if not school and profile and profile.get("target_schools"):
            school = profile["target_schools"][0]
        interests = list(filters.get("research_interests") or (profile or {}).get("interests") or [])
        major = filters.get("major") or (profile or {}).get("major")
        camp_type = filters.get("type")
        if not camp_type:
            if "预推免" in text:
                camp_type = "pre_recommend"
            elif "夏令营" in text or "开放日" in text:
                camp_type = "camp"
        mentor_id = filters.get("mentor_id") or context.get("mentor_id")

        policy_entries: list[dict[str, Any]] = []
        if effective_mode in {"policy", "profile", "positioning", "planning", "general"}:
            # 政策上下文仅对苏州大学学生或未填院校档案召回；其他院校学生不注入苏大政策
            if profile and profile.get("undergrad_school") and "苏州" not in str(profile["undergrad_school"]):
                policy_entries = []
            else:
                policy_entries = retrieve_policies(
                    college=college if effective_mode in {"policy", "profile", "planning", "general"} else None,
                    year=year,
                    question=text,
                    school="苏州大学",
                    limit=5,
                    loader=loader,
                )

        admission_entries: list[dict[str, Any]] = []
        if effective_mode in {"admissions", "positioning", "mentor", "email", "profile", "planning", "general"}:
            admission_entries = retrieve_admission_info(
                loader=loader,
                school=school,
                college=filters.get("college"),
                major=major if effective_mode == "admissions" else None,
                keyword=text if effective_mode in {"admissions", "positioning", "general", "mentor"} else None,
                year=year,
                camp_type=camp_type if effective_mode == "admissions" else None,
                research_interests=interests if effective_mode in {"positioning", "mentor", "email"} else None,
                mentor_id=mentor_id if effective_mode in {"mentor", "email"} else None,
                limit=8,
                include_universities=effective_mode in {"positioning", "general", "profile", "planning"},
                include_mentors=effective_mode in {"mentor", "email", "general", "positioning"},
            )
            # 指定导师但知识库无对应公开信息时显式返回 404，避免模型凭空编造
            if effective_mode == "email" and mentor_id and not admission_entries:
                raise AppError(404, "mentor_not_found", "未找到该导师的公开信息")
            if effective_mode == "mentor" and mentor_id and not any(e.get("category") == "mentor" for e in admission_entries):
                raise AppError(404, "mentor_not_found", "未找到该导师的公开信息")

        ctx = build_prompt_context(
            profile,
            policy_entries,
            admission_entries,
            text,
            mode=effective_mode,
            history=history,
        )
        mentor_name = None
        if effective_mode == "email":
            for entry in admission_entries:
                if entry.get("category") == "mentor":
                    mentor_name = (entry.get("data") or {}).get("name")
                    break
        metadata: dict[str, Any] = {
            "mode": effective_mode,
            "question": text,
            "student_profile": profile,
            "citations": ctx["citations"],
            "retrieved_policy": ctx["context_variables"]["retrieved_policy"],
            "retrieved_admission_info": ctx["context_variables"]["retrieved_admission_info"],
            "truncated_context": ctx["truncated_context"],
            "current_year": settings.resolved_current_year,
            "research_interests": interests,
            "mentor_name": mentor_name,
        }
        request = LLMRequest(
            messages=[LLMMessage(role=m["role"], content=m["content"]) for m in ctx["messages"]],
            metadata=metadata,
        )
        # 统一模型调用：未配置凭证或上游异常时自动降级为本地知识库生成，不抛 5xx
        result = await complete_with_fallback(request)
        content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
        content, security_redacted = chat_security.sanitize_model_output(content, user_question=text)
        meta = meta_from_result(
            result,
            truncated_context=ctx["truncated_context"],
            credibility_adjusted=adjustments["credibility_adjusted"],
        )
        if security_redacted:
            meta["security_sanitized"] = True
        if adjustments["probability_adjusted"]:
            meta["probability_adjusted"] = True
        citations = ctx["citations"]
        credibility_flags = flags_from_citations(citations, ["ai_suggestion"])
        actions = []

    now = datetime.now(timezone.utc)
    # 保证同一轮问答时间戳严格递增，避免 SQLite 在相同时间戳下返回不稳定顺序
    assistant_created_at = now + timedelta(microseconds=1)
    user_msg = Message(
        conversation_id=conversation.id,
        user_id=user.id,
        role="user",
        content=text,
        mode=effective_mode,
        citations=[],
        credibility_flags=[],
        meta={},
        created_at=now,
    )
    assistant_meta = dict(meta or {})
    if actions:
        assistant_meta["actions"] = actions
    assistant_msg = Message(
        conversation_id=conversation.id,
        user_id=user.id,
        role="assistant",
        content=content,
        mode=effective_mode,
        citations=citations,
        credibility_flags=credibility_flags,
        meta=assistant_meta,
        created_at=assistant_created_at,
    )
    db.add(user_msg)
    db.add(assistant_msg)
    conversation.mode = effective_mode
    conversation.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user_msg)
    db.refresh(assistant_msg)

    # 对话自动联动保研进度：结构化服务内部已推进，旧检索链路保持原有联动，只升不降。
    if client_service_result is None:
        if effective_mode == "policy" and citations:
            progress_service.advance_progress(db, user.id, "policy", "pending_completion", "已完成一次校内推免政策分析")
        elif effective_mode == "positioning" and citations:
            progress_service.advance_progress(db, user.id, "positioning", "pending_completion", "已生成一次院校定位结果")
        elif effective_mode in {"mentor", "email"}:
            progress_service.advance_progress(db, user.id, "mentor_contact", "in_progress", "已进行导师匹配/套磁邮件草稿")

    return {
        "conversation_id": conversation.id,
        "user_message": {
            "id": user_msg.id,
            "role": "user",
            "content": user_msg.content,
            "created_at": _iso(user_msg.created_at),
        },
        "assistant_message": {
            "id": assistant_msg.id,
            "role": "assistant",
            "content": assistant_msg.content,
            "mode": assistant_msg.mode,
            "citations": assistant_msg.citations,
            "credibility_flags": assistant_msg.credibility_flags,
            "meta": assistant_meta,
            "actions": actions,
            "created_at": _iso(assistant_msg.created_at),
        },
        "meta": assistant_meta,
        "actions": actions,
    }
