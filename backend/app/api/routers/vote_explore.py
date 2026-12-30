"""客户端接入 vote 站点 `/explore` 的接口（前缀 `/api/vote-explore`，全部要求学生 JWT）。

响应与审计不包含用户 Hash、上游会话 Cookie 或上游原始错误响应体（一键注册 Hash 仅加密绑定账号并在本人账号接口返回）；
写操作成功记录最小审计元数据（投稿 ID/选项/结果，不含评论正文或凭证）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from fastapi import APIRouter, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, ProfileRequiredUser
from app.core.errors import AppError
from app.services import audit_service, vote_explore_service, vote_submission_service

router = APIRouter(prefix="/vote-explore", tags=["vote-explore"])

VoteChoice = Literal["OQ", "刚好", "不行"]
SortChoice = Literal["time", "likes", "oq", "ok", "no"]
StanceChoice = Literal["支持", "反对"]
SchoolChoice = Literal["清北", "华五", "C9", "中九", "末九", "211", "双非", "四非"]
AdvisorChoice = Literal["好导", "羊导", "坑导"]
DirectionChoice = Literal["主流方向", "match方向", "任意方向", "横向"]
PreparationChoice = Literal["提前进组", "准备机试", "任意"]
DegreeChoice = Literal["保研", "直博", "联培", "任意"]


class VoteHashInput(BaseModel):
    """站点 Hash 登录请求：值只在内存用于一次上游登录，不记录、不回显。"""

    hash: str = Field(min_length=1, max_length=128)


class SavedVoteHashInput(BaseModel):
    """学生本人显式绑定/替换站点 Hash 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    hash: str = Field(min_length=1, max_length=128)


class VoteInput(BaseModel):
    """投票请求：严格三选一枚举。"""

    vote: VoteChoice


class CommentInput(BaseModel):
    """评论提交请求：六项固定枚举均必填。"""

    stance: StanceChoice
    school: SchoolChoice
    advisor: AdvisorChoice
    direction: DirectionChoice
    preparation: PreparationChoice
    degree: DegreeChoice


class VoteAwardInput(BaseModel):
    """投稿奖项行：仅允许四键，全部按字符串接收后由路由层校验。"""

    model_config = ConfigDict(extra="forbid")

    category: str = ""
    name: str = ""
    scope: str = ""
    rank: str = ""


class VoteResearchInput(BaseModel):
    """投稿科研经历行：仅允许七键。"""

    model_config = ConfigDict(extra="forbid")

    conferenceName: str = ""
    conferenceTier: str = ""
    result: str = ""
    authorPosition: str = ""
    direction: str = ""
    title: str = ""
    description: str = ""


class VoteTargetSchoolInput(BaseModel):
    """投稿目标院校详情：仅允许五键。"""

    model_config = ConfigDict(extra="forbid")

    tier: str = ""
    name: str = ""
    direction: str = ""
    advisor: str = ""
    degree: str = ""


class VoteOtherInfoEntryInput(BaseModel):
    """分区其他信息条目：仅允许标题与内容两键。"""

    model_config = ConfigDict(extra="forbid")

    label: str = ""
    content: str = ""


class VoteSectionOtherInfoInput(BaseModel):
    """按五分区组织的其他信息条目：未知分区键直接拒绝。"""

    model_config = ConfigDict(extra="forbid")

    school: list[VoteOtherInfoEntryInput] = Field(default_factory=list)
    rank: list[VoteOtherInfoEntryInput] = Field(default_factory=list)
    awards: list[VoteOtherInfoEntryInput] = Field(default_factory=list)
    research: list[VoteOtherInfoEntryInput] = Field(default_factory=list)
    intention: list[VoteOtherInfoEntryInput] = Field(default_factory=list)


class VoteSubmissionCreateInput(BaseModel):
    """学生投稿输入：拒绝任何额外字段（含 Hash/Cookie/只读计数等）。"""

    model_config = ConfigDict(extra="forbid")

    client_request_id: Any = None
    title: str = ""
    description: str = ""
    schoolTier: str = ""
    schoolName: str = ""
    englishType: str = ""
    englishScore: Any = 0
    rank: Any = 0
    totalStudents: Any = 0
    awards: list[VoteAwardInput] = Field(default_factory=list)
    research: list[VoteResearchInput] = Field(default_factory=list)
    otherInfo: dict[str, str] = Field(default_factory=dict)
    sectionOtherInfo: VoteSectionOtherInfoInput = Field(default_factory=VoteSectionOtherInfoInput)
    targetSchools: str = ""
    targetSchool: VoteTargetSchoolInput = Field(default_factory=VoteTargetSchoolInput)


_OTHER_INFO_KEYS = frozenset(
    {
        "research",
        "other",
        "note",
        "notes",
        "remark",
        "awards",
        "competitions",
        "internships",
        "projects",
    }
)
_CLIENT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_SUBMISSION_PAYLOAD_BYTES = 65_536
_OTHER_INFO_ERROR = "其他信息仅支持 research/other/note/notes/remark/awards/competitions/internships/projects"
_SECTION_OTHER_INFO_KEYS = ("school", "rank", "awards", "research", "intention")
_SECTION_OTHER_INFO_LABELS = {
    "school": "学校",
    "rank": "排名",
    "awards": "获奖",
    "research": "科研",
    "intention": "意向",
}
_SECTION_OTHER_INFO_PER_SECTION_MAX = 20
_SECTION_OTHER_INFO_TOTAL_MAX = 50
_SECTION_OTHER_INFO_LIMIT_ERROR = "每个分区最多添加 20 条其他信息，总计不超过 50 条"
_SECTION_OTHER_INFO_CONTENT_ERROR = "请填写其他信息内容"


def _invalid(message: str) -> None:
    raise AppError(422, "validation_error", message)


def _clean_text(value: str, max_length: int) -> str:
    if not isinstance(value, str):
        _invalid("字段填写过长或包含非法字符")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127 for ch in value):
        _invalid("字段填写过长或包含非法字符")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        _invalid("字段填写过长或包含非法字符")
    return cleaned


def _clean_target_text(value: str, max_length: int) -> str:
    if not isinstance(value, str):
        _invalid("目标院校详情填写不合法")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127 for ch in value):
        _invalid("目标院校详情填写不合法")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        _invalid("目标院校详情填写不合法")
    return cleaned


def _clean_bounded_int(value: Any, *, lower: int, upper: int, message: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        _invalid(message)
    return value


def _clean_required_int(value: Any, *, lower: int, upper: int, message: str) -> int:
    """必填整数校验：空白、None、布尔、浮点与越界值一律拒绝。"""

    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        _invalid(message)
    return value


def _normalize_section_other_info(payload: VoteSectionOtherInfoInput) -> dict[str, list[dict[str, str]]]:
    """校验并归一化五分区其他信息条目；空条目忽略，仅标题无内容拒绝。"""

    total = sum(len(getattr(payload, key)) for key in _SECTION_OTHER_INFO_KEYS)
    if total > _SECTION_OTHER_INFO_TOTAL_MAX or any(
        len(getattr(payload, key)) > _SECTION_OTHER_INFO_PER_SECTION_MAX
        for key in _SECTION_OTHER_INFO_KEYS
    ):
        _invalid(_SECTION_OTHER_INFO_LIMIT_ERROR)
    normalized: dict[str, list[dict[str, str]]] = {}
    for key in _SECTION_OTHER_INFO_KEYS:
        entries: list[dict[str, str]] = []
        for entry in getattr(payload, key):
            label = _clean_text(entry.label, 100)
            content = _clean_text(entry.content, 2000)
            if not label and not content:
                continue
            if not content:
                _invalid(_SECTION_OTHER_INFO_CONTENT_ERROR)
            entries.append({"label": label, "content": content})
        normalized[key] = entries
    return normalized


def _validate_and_normalize_submission(payload: VoteSubmissionCreateInput) -> tuple[dict[str, Any], str | None]:
    """校验并归一化投稿输入；失败只返回字段级中文说明，不回显任何输入原文。"""

    request_id: str | None = None
    if payload.client_request_id is not None:
        if not isinstance(payload.client_request_id, str) or not _CLIENT_REQUEST_ID_RE.fullmatch(
            payload.client_request_id
        ):
            _invalid("请求编号格式不合法")
        request_id = payload.client_request_id

    school_tier = _clean_text(payload.schoolTier, 200)
    if not school_tier:
        _invalid("请选择学校分区")

    rank = _clean_required_int(
        payload.rank,
        lower=1,
        upper=1_000_000,
        message="排名与总人数需为 1 到 1000000 的整数",
    )
    total_students = _clean_required_int(
        payload.totalStudents,
        lower=1,
        upper=1_000_000,
        message="排名与总人数需为 1 到 1000000 的整数",
    )
    if rank > total_students:
        _invalid("排名不能大于总人数")

    target_tier = _clean_target_text(payload.targetSchool.tier, 100)
    if not target_tier:
        _invalid("请选择目标级别")
    target_advisor = _clean_target_text(payload.targetSchool.advisor, 200)
    if not target_advisor:
        _invalid("请选择老师")
    target_name = _clean_target_text(payload.targetSchool.name, 300)
    target_direction = _clean_target_text(payload.targetSchool.direction, 300) or "任意"
    target_degree = _clean_target_text(payload.targetSchool.degree, 100) or "随意"
    target_school = {
        "tier": target_tier,
        "name": target_name,
        "direction": target_direction,
        "advisor": target_advisor,
        "degree": target_degree,
    }

    title = _clean_text(payload.title, 500)
    description = _clean_text(payload.description, 5000)
    school_name = _clean_text(payload.schoolName, 300)
    english_type = _clean_text(payload.englishType, 100)
    english_score = _clean_bounded_int(
        payload.englishScore,
        lower=0,
        upper=1000,
        message="英语成绩需为 0 到 1000 的整数",
    )

    if len(payload.awards) > 100:
        _invalid("奖项每行需填写名称且不超过 100 条")
    awards: list[dict[str, str]] = []
    for award in payload.awards:
        name = _clean_text(award.name, 300)
        if not name:
            _invalid("奖项每行需填写名称且不超过 100 条")
        awards.append(
            {
                "category": _clean_text(award.category, 200),
                "name": name,
                "scope": _clean_text(award.scope, 200),
                "rank": _clean_text(award.rank, 200),
            }
        )

    if len(payload.research) > 100:
        _invalid("科研经历每行至少填写会议、题目或方向之一且不超过 100 条")
    research: list[dict[str, str]] = []
    for entry in payload.research:
        cleaned = {
            "conferenceName": _clean_text(entry.conferenceName, 300),
            "conferenceTier": _clean_text(entry.conferenceTier, 200),
            "result": _clean_text(entry.result, 200),
            "authorPosition": _clean_text(entry.authorPosition, 200),
            "direction": _clean_text(entry.direction, 300),
            "title": _clean_text(entry.title, 500),
            "description": _clean_text(entry.description, 2000),
        }
        if not (cleaned["conferenceName"] or cleaned["title"] or cleaned["direction"]):
            _invalid("科研经历每行至少填写会议、题目或方向之一且不超过 100 条")
        research.append(cleaned)

    if len(payload.otherInfo) > 50:
        _invalid(_OTHER_INFO_ERROR)
    other_info: dict[str, str] = {}
    for key, raw_value in payload.otherInfo.items():
        if key not in _OTHER_INFO_KEYS:
            _invalid(_OTHER_INFO_ERROR)
        cleaned_value = _clean_text(raw_value, 2000)
        if cleaned_value:
            other_info[key] = cleaned_value

    section_other_info = _normalize_section_other_info(payload.sectionOtherInfo)
    target_schools = _clean_text(payload.targetSchools, 5000)

    normalized: dict[str, Any] = {
        "title": title,
        "description": description,
        "schoolTier": school_tier,
        "schoolName": school_name,
        "englishType": english_type,
        "englishScore": english_score,
        "rank": rank,
        "totalStudents": total_students,
        "awards": awards,
        "research": research,
        "otherInfo": other_info,
        "sectionOtherInfo": section_other_info,
        "targetSchools": target_schools,
        "targetSchool": target_school,
    }
    size_probe = dict(normalized)
    if request_id is not None:
        size_probe["client_request_id"] = request_id
    if len(json.dumps(size_probe, ensure_ascii=False).encode("utf-8")) > _MAX_SUBMISSION_PAYLOAD_BYTES:
        _invalid("投稿内容总长度超过限制")
    return normalized, request_id


@router.get("/meta")
def vote_explore_meta(_user: ProfileRequiredUser):
    """前端元数据 `GET /api/vote-explore/meta`（不含任何凭证）。"""

    return vote_explore_service.meta()


@router.post("/session")
def create_vote_session(payload: VoteHashInput, user: ProfileRequiredUser, db: DbSession):
    """提交 Hash 建立站点会话 `POST /api/vote-explore/session`。"""

    try:
        result = vote_explore_service.login(user.id, payload.hash)
    except AppError as exc:
        audit_service.write_audit(
            db,
            audit_service.ACTION_VOTE_EXPLORE_LOGIN,
            actor_type="student",
            actor_id=user.id,
            actor_username=user.username,
            detail={"result": "failed", "reason": exc.code},
        )
        db.commit()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_LOGIN,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"result": "success"},
    )
    db.commit()
    return result


@router.post("/session/saved")
def create_vote_session_from_saved_hash(user: ProfileRequiredUser, db: DbSession, response: Response):
    """使用当前账号已保存 Hash 建立站点会话 `POST /api/vote-explore/session/saved`（不回显 Hash）。"""

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    try:
        result = vote_explore_service.login_with_saved_hash(user.id, db=db)
    except AppError as exc:
        audit_service.write_audit(
            db,
            audit_service.ACTION_VOTE_EXPLORE_LOGIN,
            actor_type="student",
            actor_id=user.id,
            actor_username=user.username,
            detail={"result": "failed", "reason": exc.code, "method": "saved_hash"},
        )
        db.commit()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_LOGIN,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"result": "success", "method": "saved_hash"},
    )
    db.commit()
    return result


@router.get("/account")
def get_vote_account(user: ProfileRequiredUser, db: DbSession, response: Response):
    """当前学生账号与站点会话同步状态 `GET /api/vote-explore/account`：仅本人可见已保存 Hash。"""

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return vote_explore_service.account_status(user.id, student_username=user.username, db=db)


@router.put("/saved-hash")
def bind_saved_vote_hash(payload: SavedVoteHashInput, user: ProfileRequiredUser, db: DbSession, response: Response):
    """学生本人显式绑定或替换账号 Hash `PUT /api/vote-explore/saved-hash`（不回显 Hash）。"""

    from app.services import vote_hash_service

    if not vote_hash_service.is_valid_hash(payload.hash):
        raise AppError(422, "invalid_hash", "Hash 格式不合法")
    try:
        row = vote_hash_service.save_hash(
            db,
            user.id,
            payload.hash,
            source="owner_set",
            site_base_url=vote_hash_service.current_site_base_url(),
        )
    except AppError:
        db.rollback()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_VOTE_HASH_SET,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"result": "success", "source": "owner_set"},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "ok": True,
        "saved_hash_status": "saved",
        "saved_hash_saved_at": row.saved_at.isoformat() if row.saved_at else None,
    }


@router.delete("/saved-hash")
def clear_saved_vote_hash(user: ProfileRequiredUser, db: DbSession, response: Response):
    """学生本人清除账号绑定 Hash `DELETE /api/vote-explore/saved-hash`。"""

    from app.services import vote_hash_service

    vote_hash_service.clear_hash(db, user.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_VOTE_HASH_CLEAR,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"result": "success"},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"ok": True, "saved_hash_status": "none"}


@router.post("/register")
def register_vote_account(user: ProfileRequiredUser, db: DbSession):
    """新用户注册并建立站点会话 `POST /api/vote-explore/register`（Hash 加密绑定账号、响应不回显）。"""

    try:
        result = vote_explore_service.register(user.id, db=db)
    except AppError as exc:
        audit_service.write_audit(
            db,
            audit_service.ACTION_VOTE_EXPLORE_REGISTER,
            actor_type="student",
            actor_id=user.id,
            actor_username=user.username,
            detail={"result": "failed", "reason": exc.code},
        )
        db.commit()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_REGISTER,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"result": "success", "source": "register"},
    )
    db.commit()
    return result


@router.get("/session")
def get_vote_session(user: ProfileRequiredUser):
    """查询当前学生是否已建立站点会话 `GET /api/vote-explore/session`。"""

    return vote_explore_service.session_status(user.id)


@router.delete("/session")
def delete_vote_session(user: ProfileRequiredUser, db: DbSession):
    """清理当前学生站点会话 `DELETE /api/vote-explore/session`。"""

    result = vote_explore_service.logout(user.id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_LOGOUT,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
    )
    db.commit()
    return result


@router.get("/explore")
def get_vote_explore(user: ProfileRequiredUser, sort: SortChoice = Query(default="time")):
    """拉取并归一化 vote `/explore` 列表 `GET /api/vote-explore/explore`。"""

    return vote_explore_service.list_explore(user.id, sort=sort)


@router.post("/submissions", status_code=201)
def create_vote_submission(
    payload: VoteSubmissionCreateInput,
    user: ProfileRequiredUser,
    db: DbSession,
    response: Response,
):
    """学生提交保研定位投稿并由服务端转发至站点；审计仅记录最小元数据，不含投稿正文。"""

    record_id: str | None = None
    try:
        form, request_id = _validate_and_normalize_submission(payload)
        body: dict[str, Any] = dict(form)
        if request_id is not None:
            body["client_request_id"] = request_id
        result = vote_submission_service.create_and_forward_submission(db, user, body)
    except AppError as exc:
        details = exc.details or {}
        record_id = details.get("record_id") if isinstance(details.get("record_id"), str) else None
        status = details.get("status") if isinstance(details.get("status"), str) else None
        result_label = "rejected"
        if record_id:
            result_label = "unknown" if status == "unknown" else "failed"
        audit_service.write_audit(
            db,
            audit_service.ACTION_VOTE_EXPLORE_SUBMIT,
            actor_type="student",
            actor_id=user.id,
            actor_username=user.username,
            target_type="vote_explore_submission",
            target_id=record_id,
            detail={
                "local_record_id": record_id,
                "site_submission_id": None,
                "status": status,
                "result": result_label,
                "error_code": exc.code,
                "retryable": status == "failed",
            },
        )
        db.commit()
        raise

    record = result["record"]
    replayed = bool(result.get("replayed"))
    if replayed:
        response.status_code = 200
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_SUBMIT,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        target_type="vote_explore_submission",
        target_id=record["id"],
        detail={
            "local_record_id": record["id"],
            "site_submission_id": record.get("site_submission_id"),
            "status": record.get("status"),
            "result": "replayed" if replayed else "success",
            "error_code": None,
            "retryable": bool(record.get("retryable")),
        },
    )
    db.commit()
    return result


@router.get("/my-submissions")
def get_my_vote_submissions(
    user: ProfileRequiredUser,
    db: DbSession,
    refresh: bool = Query(default=False),
):
    """读取当前学生的本地投稿映射并按站点投稿编号回读反馈 `GET /api/vote-explore/my-submissions`。"""

    return vote_submission_service.list_my_submissions(db, user, refresh=refresh)


@router.get("/submissions/{submission_id}")
def get_vote_submission(
    user: ProfileRequiredUser,
    submission_id: int = Path(..., gt=0, le=2_147_483_647),
):
    """获取投稿详情与评论 `GET /api/vote-explore/submissions/{id}`。"""

    return vote_explore_service.get_submission_detail(user.id, submission_id)


@router.post("/submissions/{submission_id}/vote")
def vote_submission(
    payload: VoteInput,
    user: ProfileRequiredUser,
    db: DbSession,
    submission_id: int = Path(..., gt=0, le=2_147_483_647),
):
    """代提交投票 `POST /api/vote-explore/submissions/{id}/vote`。"""

    result = vote_explore_service.vote_submission(user.id, submission_id, payload.vote)
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_VOTE,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"submission_id": submission_id, "vote": payload.vote},
    )
    db.commit()
    return result


@router.post("/submissions/{submission_id}/like")
def like_submission(
    user: ProfileRequiredUser,
    db: DbSession,
    submission_id: int = Path(..., gt=0, le=2_147_483_647),
):
    """代提交点赞/取消点赞 `POST /api/vote-explore/submissions/{id}/like`。"""

    result = vote_explore_service.like_submission(user.id, submission_id)
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_LIKE,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"submission_id": submission_id, "isLiked": result["isLiked"]},
    )
    db.commit()
    return result


@router.get("/submissions/{submission_id}/comments")
def get_vote_comments(
    user: ProfileRequiredUser,
    submission_id: int = Path(..., gt=0, le=2_147_483_647),
):
    """读取投稿评论 `GET /api/vote-explore/submissions/{id}/comments`。"""

    return vote_explore_service.get_comments(user.id, submission_id)


@router.post("/submissions/{submission_id}/comments")
def post_vote_comment(
    payload: CommentInput,
    user: ProfileRequiredUser,
    db: DbSession,
    submission_id: int = Path(..., gt=0, le=2_147_483_647),
):
    """发表评论 `POST /api/vote-explore/submissions/{id}/comments`（审计不记录正文）。"""

    result = vote_explore_service.post_comment(user.id, submission_id, payload.model_dump())
    audit_service.write_audit(
        db,
        audit_service.ACTION_VOTE_EXPLORE_COMMENT,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        detail={"submission_id": submission_id},
    )
    db.commit()
    return result
