"""五项核心服务 + 规划 / 套磁邮件结构化接口路由。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import DbSession, ProfileRequiredUser
from app.schemas import (
    AdmissionsSearchInput,
    EmailDraftInput,
    MentorMatchInput,
    PlanningInput,
    PolicyAnalyzeInput,
    PositioningInput,
    ProfileAssessInput,
)
from app.services import (
    admissions_service,
    email_service,
    mentor_service,
    planning_service,
    policy_service,
    positioning_service,
    profile_assess_service,
)

router = APIRouter(prefix="/services", tags=["services"])


@router.get("/profile/assessment")
def latest_profile_assessment(user: ProfileRequiredUser, db: DbSession):
    """读取当前用户最近一次已保存的背景评估，只读数据库，不调用大模型。"""

    return profile_assess_service.get_assessment(db, user.id)


@router.post("/profile/assess")
async def assess_profile(payload: ProfileAssessInput, user: ProfileRequiredUser, db: DbSession):
    """个人保研画像/背景评估 `POST /api/services/profile/assess`（需登录）。


    请求体 `ProfileAssessInput{message?, profile_override?}`，`profile_override` 仅用于本次临时计算不落库。
    返回 `{assessment{dimensions,strengths,gaps,recommendations,next_actions,narrative}, recommended_mode, citations, credibility_flags, meta}`。
    """

    return await profile_assess_service.assess_profile(
        db, user.id, message=payload.message, profile_override=payload.profile_override
    )


@router.post("/policy/analyze")
async def analyze_policy(payload: PolicyAnalyzeInput, user: ProfileRequiredUser, db: DbSession):
    """苏大推免政策分析 `POST /api/services/policy/analyze`（需登录）。


    请求体 `PolicyAnalyzeInput{college?, policy_year?, question?}`；严格按学院隔离，未指定学院时仅返回校级条目。
    返回 `{answer, matched_policies, conditions, missing_data, citations, credibility_flags, meta}`。
    """

    return await policy_service.analyze_policy(
        db, user.id, college=payload.college, policy_year=payload.policy_year, question=payload.question
    )


@router.post("/positioning")
async def positioning(payload: PositioningInput, user: ProfileRequiredUser, db: DbSession):
    """保研院校定位 `POST /api/services/positioning`（需登录）。


    请求体 `PositioningInput{target_region?, research_interests?, preferred_schools?, limit}`；
    定位单元为「学校+学院」：返回 `{groups{reach, match, safe_or_expand}, criteria_note, narrative, citations, credibility_flags, meta}`；
    每个定位单元含 `college/unit_key/unit_level/policy_refs/policy_match/com_analysis/policy_verification/recommendation_status`，
    仅输出定性分组、不输出录取概率；缺少政策依据时标注未核验缺口。
    """

    return await positioning_service.position_schools(
        db,
        user.id,
        target_region=payload.target_region,
        research_interests=payload.research_interests,
        preferred_schools=payload.preferred_schools,
        limit=payload.limit,
    )


@router.post("/admissions/search")
async def admissions_search(payload: AdmissionsSearchInput, user: ProfileRequiredUser, db: DbSession):
    """夏令营/预推免/推免通知检索 `POST /api/services/admissions/search`（需登录）。


    请求体 `AdmissionsSearchInput{type?, school?, college?, major?, year?, keyword?, deadline_after?, limit}`；
    日期参数非法返回 422 `invalid_date`；返回 `{items, notices, narrative, citations, credibility_flags, meta}`，非当年条目强制标注历史参考。
    """

    return await admissions_service.search_admissions(
        db,
        user.id,
        type=payload.type,
        school=payload.school,
        college=payload.college,
        major=payload.major,
        year=payload.year,
        keyword=payload.keyword,
        deadline_after=payload.deadline_after,
        limit=payload.limit,
    )


@router.post("/mentors/match")
async def mentors_match(payload: MentorMatchInput, user: ProfileRequiredUser, db: DbSession):
    """导师匹配 `POST /api/services/mentors/match`（需登录）。


    请求体 `MentorMatchInput{school?, college?, research_interests?, mentor_id?, limit}`；指定不存在的 `mentor_id` 返回 404 `mentor_not_found`。
    返回 `{matches, narrative, citations, credibility_flags, meta}`，缺失联系方式/招生信息以中性缺口说明返回（可信度字段保留供后台使用）。
    """

    return await mentor_service.match_mentors(
        db,
        user.id,
        school=payload.school,
        college=payload.college,
        research_interests=payload.research_interests,
        mentor_id=payload.mentor_id,
        limit=payload.limit,
    )


@router.post("/emails/draft")
async def emails_draft(payload: EmailDraftInput, user: ProfileRequiredUser, db: DbSession):
    """套磁邮件草稿 `POST /api/services/emails/draft`（需登录；仅生成草稿，无发送端点）。


    请求体 `EmailDraftInput{mentor_id?, mentor_name?, school?, language, tone, length, focus?, custom_instructions?}`；
    返回 `{subject, body, language, tone, length, mentor, tips, warnings, cited_mentor_publications, citations, credibility_flags, meta}`。
    """

    return await email_service.draft_email(
        db,
        user.id,
        mentor_id=payload.mentor_id,
        mentor_name=payload.mentor_name,
        school=payload.school,
        mentor_homepage=payload.mentor_homepage,
        mentor_college=payload.mentor_college,
        mentor_research_interests=payload.mentor_research_interests,
        language=payload.language,
        tone=payload.tone,
        length=payload.length,
        focus=payload.focus,
        custom_instructions=payload.custom_instructions,
    )


@router.get("/emails/history")
def email_drafts(
    user: ProfileRequiredUser,
    db: DbSession,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
):
    """读取当前用户已保存的套磁邮件草稿历史 `GET /api/services/emails/history`（需登录）。


    返回 `{items, total}`，仅包含当前用户的 `email_draft` 服务记录；按生成时间倒序。
    草稿只读保留，系统不提供发送能力。
    """

    return email_service.list_email_drafts(db, user.id, limit=limit, offset=offset)


@router.post("/planning")
async def planning(payload: PlanningInput, user: ProfileRequiredUser, db: DbSession):
    """长期保研准备规划 `POST /api/services/planning`（需登录）。


    请求体 `PlanningInput{horizon, message?}`；按年级阶段生成任务，返回 `{stages, narrative, citations, credibility_flags, meta}`。
    """

    return await planning_service.build_planning(
        db, user.id, horizon=payload.horizon, message=payload.message
    )
