"""保研定位投稿转发与反馈回读服务。

核心边界：
- 创建投稿接口按站点既有接口风格推断（默认值 `generic_json` + `/api/submissions` + `id`，
  尚未在真实站点验证），用户已接受可能提交失败或重复投稿的风险；管理员可显式设 `disabled` 关闭；
- 使用当前学生内存站点会话 Cookie 向站点转发，仅在配置启用且路径合法时发起请求；
- 只有上游返回 2xx 且解析到合法正整数站点投稿编号并成功落库后，才标记 `forwarded`；
- 失败按状态码映射固定中文错误，不透传上游响应体、Cookie 或 Hash；不自动重试；
- 反馈仅在查询时按站点投稿编号回读，不落本地、不编造 0 值；不可用时给出中文原因。
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import User, VoteSubmissionRecord
from app.services import vote_explore_service
from app.services.runtime_config_service import get_effective_settings

SUBMIT_NOT_CONFIGURED_MESSAGE = "投稿功能暂不可用，请稍后重试。"
SUBMIT_UNAVAILABLE_MESSAGE = "保研定位当前暂未开放，暂时无法提交投稿。"
SUBMIT_READY_MESSAGE = "填写后将由本平台服务端转发至保研定位网站，供站点用户投票、点赞与评论；提交后按站点投稿编号回读反馈。"
_SUBMIT_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]*$")
_MAX_SUBMISSION_ID = 2_147_483_647

_ALLOWED_ADAPTERS = ("disabled", "generic_json")
# 测试可注入自定义适配器，验证「可替换」而无需改动调用方。
_adapter_override: "VoteSubmissionAdapter | None" = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _settings():
    return get_effective_settings()


def _is_valid_submit_path(path: str) -> bool:
    if not path or len(path) > 300 or not path.startswith("/") or path.startswith("//"):
        return False
    if "://" in path or "//" in path or any(ch in path for ch in "?#\\"):
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return False
    return bool(_SUBMIT_PATH_RE.fullmatch(path))


def _extract_submission_id(data: Any, id_field: str) -> int:
    """按点号路径从上游响应中提取正整数投稿编号；不接受布尔、浮点、0、负数或越界值。"""

    current: Any = data
    for part in (id_field or "id").split("."):
        if not isinstance(current, dict) or part not in current:
            raise AppError(
                502,
                "vote_submit_response_invalid",
                "目标站点未返回有效投稿编号，投稿结果未知，请先核对站点投稿列表",
            )
        current = current.get(part)
    if isinstance(current, bool):
        raise AppError(
            502,
            "vote_submit_response_invalid",
            "目标站点未返回有效投稿编号，投稿结果未知，请先核对站点投稿列表",
        )
    if isinstance(current, str):
        text = current.strip()
        if not text.isdigit():
            raise AppError(
                502,
                "vote_submit_response_invalid",
                "目标站点未返回有效投稿编号，投稿结果未知，请先核对站点投稿列表",
            )
        current = int(text)
    if not isinstance(current, int) or current <= 0 or current > _MAX_SUBMISSION_ID:
        raise AppError(
            502,
            "vote_submit_response_invalid",
            "目标站点未返回有效投稿编号，投稿结果未知，请先核对站点投稿列表",
        )
    return current


class VoteSubmissionAdapter:
    """投稿转发适配器协议：构造上游请求载荷并解析响应中的站点投稿编号。"""

    name = "disabled"

    def build_payload(self, form: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def parse_submission_id(self, data: Any, id_field: str) -> int:
        return _extract_submission_id(data, id_field)


class DisabledAdapter(VoteSubmissionAdapter):
    """显式关闭适配器：管理员关闭投稿转发时不构造载荷、不发起请求。"""

    name = "disabled"

    def build_payload(self, form: dict[str, Any]) -> dict[str, Any]:
        raise AppError(503, "vote_submit_not_configured", SUBMIT_NOT_CONFIGURED_MESSAGE)


class GenericJsonAdapter(VoteSubmissionAdapter):
    """默认启用的 JSON 载荷适配器：按站点既有读取字段推断构造投稿载荷，尚未在真实站点验证。"""

    name = "generic_json"

    def build_payload(self, form: dict[str, Any]) -> dict[str, Any]:
        raw_target = form.get("targetSchool")
        target = raw_target if isinstance(raw_target, dict) else {}
        target_school = {
            "tier": target.get("tier", "") if isinstance(target.get("tier"), str) else "",
            "name": target.get("name", "") if isinstance(target.get("name"), str) else "",
            "direction": (
                target.get("direction", "") if isinstance(target.get("direction"), str) else ""
            )
            or "任意",
            "advisor": target.get("advisor", "") if isinstance(target.get("advisor"), str) else "",
            "degree": (
                target.get("degree", "") if isinstance(target.get("degree"), str) else ""
            )
            or "随意",
        }
        raw_section = form.get("sectionOtherInfo")
        section_source = raw_section if isinstance(raw_section, dict) else {}
        section_other_info: dict[str, list[dict[str, Any]]] = {}
        for key in ("school", "rank", "awards", "research", "intention"):
            value = section_source.get(key)
            section_other_info[key] = copy.deepcopy(value) if isinstance(value, list) else []
        payload: dict[str, Any] = {
            "schoolTier": form.get("schoolTier", ""),
            "schoolName": form.get("schoolName", ""),
            "englishType": form.get("englishType", ""),
            "rank": form.get("rank", 0),
            "totalStudents": form.get("totalStudents", 0),
            "awards": copy.deepcopy(form.get("awards", [])),
            "research": copy.deepcopy(form.get("research", [])),
            "sectionOtherInfo": section_other_info,
            "targetSchool": target_school,
        }
        english_score = form.get("englishScore", 0)
        if isinstance(english_score, int) and not isinstance(english_score, bool) and english_score > 0:
            payload["englishScore"] = english_score
        legacy_other_info = form.get("otherInfo")
        if isinstance(legacy_other_info, dict) and legacy_other_info:
            payload["otherInfo"] = copy.deepcopy(legacy_other_info)
        target_schools = form.get("targetSchools")
        if isinstance(target_schools, str) and target_schools:
            payload["targetSchools"] = target_schools
        for optional in ("title", "description"):
            value = form.get(optional)
            if isinstance(value, str) and value:
                payload[optional] = value
        return payload


ADAPTERS: dict[str, VoteSubmissionAdapter] = {
    "disabled": DisabledAdapter(),
    "generic_json": GenericJsonAdapter(),
}


def _resolve_submit_config(settings) -> tuple[VoteSubmissionAdapter, str, str, bool, bool]:
    """解析当前生效的适配器、路径、编号字段与配置状态（不发起任何外部请求）。"""

    raw_adapter = str(getattr(settings, "vote_explore_submit_adapter", "disabled") or "disabled").strip()
    adapter = ADAPTERS.get(raw_adapter, ADAPTERS["disabled"])
    if _adapter_override is not None:
        adapter = _adapter_override
    path = str(getattr(settings, "vote_explore_submit_path", "") or "").strip()
    id_field = str(getattr(settings, "vote_explore_submit_id_field", "id") or "id").strip() or "id"
    configured = adapter.name != "disabled" and _is_valid_submit_path(path)
    base = str(getattr(settings, "vote_explore_base_url", "") or "").strip().rstrip("/")
    enabled = bool(getattr(settings, "vote_explore_enabled", False) and base.startswith("https://"))
    return adapter, path, id_field, configured, enabled


def submit_create_availability(settings) -> dict[str, Any]:
    """构造元数据中的投稿能力说明（只读配置，不发起网络请求，不含敏感词）。"""

    adapter, _path, _id_field, configured, enabled = _resolve_submit_config(settings)
    available = bool(configured and enabled)
    if not configured:
        notice = SUBMIT_NOT_CONFIGURED_MESSAGE
    elif not enabled:
        notice = SUBMIT_UNAVAILABLE_MESSAGE
    else:
        notice = SUBMIT_READY_MESSAGE
    return {
        "available": available,
        "configured": configured,
        "adapter": adapter.name,
        "notice": notice,
    }


def serialize_record(record: VoteSubmissionRecord) -> dict[str, Any]:
    """序列化本地投稿映射记录（仅正文内容与元数据，不含任何凭证）。"""

    return {
        "id": record.id,
        "status": record.status,
        "site_submission_id": record.site_submission_id,
        "site_base_url": record.site_base_url,
        "adapter": record.adapter_name,
        "payload": copy.deepcopy(record.payload_json or {}),
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
        "forwarded_at": _iso(record.forwarded_at),
        "error_code": record.error_code,
        "error_message": record.error_message,
        "retryable": bool(record.retryable),
    }


def _persist_failure(
    db: Session,
    record: VoteSubmissionRecord,
    *,
    status: str,
    error_code: str,
    message: str,
    http_status: int,
    retryable: bool,
) -> None:
    """把明确失败或结果不确定写入本地记录后抛出固定中文错误（不伪造成功）。"""

    record_id = record.id
    now = _utcnow()
    record.status = status
    record.error_code = error_code
    record.error_message = message
    record.retryable = retryable
    record.updated_at = now
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
    raise AppError(http_status, error_code, message, {"record_id": record_id, "status": status})


def _existing_attempt_error(existing: VoteSubmissionRecord) -> AppError:
    if existing.status == "submitting":
        return AppError(
            409,
            "vote_submit_in_progress",
            "投稿正在提交中，请稍后刷新查看结果",
            {"record_id": existing.id, "status": existing.status},
        )
    return AppError(
        409,
        "vote_submit_previous_attempt",
        "该投稿请求此前已提交过，请刷新记录后决定是否重新填写提交",
        {"record_id": existing.id, "status": existing.status},
    )


def create_and_forward_submission(
    db: Session,
    user: Any,
    payload: dict[str, Any],
    settings=None,
) -> dict[str, Any]:
    """创建本地映射并转发投稿至站点；仅解析到合法投稿编号并落库后才标记成功。"""

    settings = settings or _settings()
    form = {key: copy.deepcopy(value) for key, value in payload.items() if key != "client_request_id"}
    raw_request_id = payload.get("client_request_id")
    request_id = raw_request_id if isinstance(raw_request_id, str) and raw_request_id else None

    base = vote_explore_service.require_base_url(settings)
    adapter, path, id_field, configured, _enabled = _resolve_submit_config(settings)
    if not configured:
        raise AppError(503, "vote_submit_not_configured", SUBMIT_NOT_CONFIGURED_MESSAGE)
    cookies = vote_explore_service.session_cookies_or_error(user.id, settings)

    if request_id:
        existing = db.scalar(
            select(VoteSubmissionRecord).where(
                VoteSubmissionRecord.user_id == user.id,
                VoteSubmissionRecord.client_request_id == request_id,
            )
        )
        if existing is not None:
            if existing.status == "forwarded":
                return {
                    "record": serialize_record(existing),
                    "replayed": True,
                    "notice": f"投稿已转发至站点，投稿编号 #{existing.site_submission_id}",
                }
            raise _existing_attempt_error(existing)

    upstream_payload = adapter.build_payload(form)
    record = VoteSubmissionRecord(
        user_id=user.id,
        client_request_id=request_id,
        site_base_url=base,
        status="submitting",
        adapter_name=adapter.name,
        payload_json=form,
        retryable=False,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if request_id:
            existing = db.scalar(
                select(VoteSubmissionRecord).where(
                    VoteSubmissionRecord.user_id == user.id,
                    VoteSubmissionRecord.client_request_id == request_id,
                )
            )
            if existing is not None:
                if existing.status == "forwarded":
                    return {
                        "record": serialize_record(existing),
                        "replayed": True,
                        "notice": f"投稿已转发至站点，投稿编号 #{existing.site_submission_id}",
                    }
                raise _existing_attempt_error(existing) from exc
        raise AppError(500, "vote_submit_record_failed", "投稿记录保存失败，请稍后重试") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError(500, "vote_submit_record_failed", "投稿记录保存失败，请稍后重试") from exc

    url = f"{base}{path}"
    try:
        with vote_explore_service.open_upstream_client(settings, cookies) as client:
            response = client.post(url, json=upstream_payload)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _persist_failure(
            db,
            record,
            status="failed",
            error_code="vote_upstream_error",
            message="无法连接目标站点，请稍后重试",
            http_status=502,
            retryable=True,
        )
    except httpx.TimeoutException:
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_upstream_timeout",
            message="目标站点响应超时，投稿结果未知，请先核对站点投稿列表，避免重复提交",
            http_status=504,
            retryable=False,
        )
    except httpx.HTTPError:
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_upstream_error",
            message="目标站点暂时不可用，投稿结果未知，请先核对站点投稿列表，避免重复提交",
            http_status=502,
            retryable=False,
        )

    try:
        vote_explore_service.ensure_response_size(response)
    except AppError:
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_upstream_error",
            message="目标站点暂时不可用，投稿结果未知，请先核对站点投稿列表，避免重复提交",
            http_status=502,
            retryable=False,
        )

    status_code = response.status_code
    if status_code in (401, 403):
        vote_explore_service.drop_user_session(user.id)
        vote_explore_service.clear_user_cache(user.id)
        _persist_failure(
            db,
            record,
            status="failed",
            error_code="vote_session_expired",
            message="站点会话已过期，请重新输入 Hash",
            http_status=401,
            retryable=True,
        )
    if status_code == 429:
        _persist_failure(
            db,
            record,
            status="failed",
            error_code="vote_rate_limited",
            message="目标站点请求过于频繁，请稍后再试",
            http_status=429,
            retryable=True,
        )
    if 300 <= status_code < 400:
        _persist_failure(
            db,
            record,
            status="failed",
            error_code="vote_upstream_error",
            message="目标站点返回异常重定向，已中止请求",
            http_status=502,
            retryable=True,
        )
    if 400 <= status_code < 500:
        _persist_failure(
            db,
            record,
            status="failed",
            error_code="vote_submit_rejected",
            message="站点拒绝了本次投稿，请检查填写内容后重试",
            http_status=422,
            retryable=True,
        )
    if status_code >= 500:
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_upstream_error",
            message="目标站点暂时不可用，投稿结果未知，请先核对站点投稿列表，避免重复提交",
            http_status=502,
            retryable=False,
        )
    if not (200 <= status_code < 300):
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_upstream_error",
            message="目标站点返回异常响应，投稿结果未知，请先核对站点投稿列表，避免重复提交",
            http_status=502,
            retryable=False,
        )

    try:
        data = vote_explore_service.parse_json_response(response)
        site_submission_id = adapter.parse_submission_id(data, id_field)
    except AppError as exc:
        _persist_failure(
            db,
            record,
            status="unknown",
            error_code="vote_submit_response_invalid",
            message=exc.message if exc.code == "vote_submit_response_invalid" else "目标站点未返回有效投稿编号，投稿结果未知，请先核对站点投稿列表",
            http_status=502,
            retryable=False,
        )

    record_id = record.id
    now = _utcnow()
    record.status = "forwarded"
    record.site_submission_id = site_submission_id
    record.forwarded_at = now
    record.updated_at = now
    record.error_code = None
    record.error_message = None
    record.retryable = False
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError(
            500,
            "vote_submit_record_failed",
            "投稿已发送至站点，但本地记录保存失败，请先核对站点投稿列表，避免重复提交",
            {"record_id": record_id, "status": "unknown"},
        ) from exc
    return {
        "record": serialize_record(record),
        "replayed": False,
        "notice": f"投稿已转发至站点，投稿编号 #{site_submission_id}",
    }


def _unavailable_feedback(reason: str, notice: str) -> dict[str, Any]:
    return {"available": False, "reason": reason, "notice": notice}


def _record_not_forwarded_notice(status: str) -> str:
    if status == "submitting":
        return "投稿正在提交中，暂无可回读的站点反馈"
    if status == "failed":
        return "投稿未成功转发，暂无可回读的站点反馈"
    if status == "unknown":
        return "投稿结果待确认，暂无可回读的站点反馈，请先核对站点投稿列表"
    return "投稿尚未成功转发，暂无可回读的站点反馈"


def list_all_submissions(db: Session, *, page: int = 1, page_size: int = 20, q: str | None = None) -> dict[str, Any]:
    """运营控制台分页查看客户端保研定位投稿记录（含所属学生账号与站点投稿编号）。"""

    from app.db.models import User

    stmt = (
        select(VoteSubmissionRecord, User)
        .outerjoin(User, User.id == VoteSubmissionRecord.user_id)
        .order_by(VoteSubmissionRecord.created_at.desc(), VoteSubmissionRecord.id.desc())
    )
    rows = list(db.execute(stmt).all())
    keyword = (q or "").strip().lower()
    items: list[dict[str, Any]] = []
    for record, user in rows:
        data = serialize_record(record)
        data["user_id"] = record.user_id
        data["username"] = user.username if user is not None else None
        if keyword and keyword not in " ".join(
            [str(data.get("username") or ""), str(record.status or ""), str(record.error_message or ""),
             str(record.payload_json or "")]
        ).lower():
            continue
        items.append(data)
    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "total": total, "page": page, "page_size": page_size}


def _login_with_saved_hash(db: Session, user_id: str, settings: Any) -> tuple[bool, str | None]:
    """用学生已绑定的 Hash 建立站点会话；未绑定或登录失败返回 (False, 中文原因)。"""

    from app.services import vote_hash_service

    saved_hash = vote_hash_service.get_hash(db, user_id)
    if not saved_hash:
        return False, "暂无可回读的站点反馈"
    try:
        vote_explore_service.login(user_id, saved_hash, settings)
        return True, None
    except AppError as exc:
        return False, "暂无可回读的站点反馈"
    except Exception:  # noqa: BLE001
        return False, "目标站点暂时不可用，请稍后重试"


def get_submission_detail_for_admin(db: Session, record_id: str) -> dict[str, Any]:
    """运营控制台查看单条客户端投稿详情：完整投稿信息 + 站点反馈（投票/点赞/评论列表）。"""

    record = db.get(VoteSubmissionRecord, record_id)
    if record is None:
        raise AppError(404, "vote_submission_not_found", "投稿记录不存在")
    user = db.get(User, record.user_id) if record.user_id else None
    data = serialize_record(record)
    data = {key: value for key, value in data.items() if key != "payload"}
    data["payload"] = copy.deepcopy(record.payload_json or {})
    data["user_id"] = record.user_id
    data["username"] = user.username if user is not None else None
    data["feedback"] = {
        "available": False,
        "notice": "投稿尚未转发到站点，暂无站点反馈" if record.status != "forwarded" else "暂无法回读站点反馈",
    }
    data["comments"] = []
    data["comment_total"] = 0
    if record.status == "forwarded" and record.site_submission_id:
        if user is None:
            data["feedback"] = {"available": False, "notice": "投稿所属客户端账号不存在，无法回读站点反馈"}
        else:
            def populate_feedback(detail: dict[str, Any]) -> None:
                item = detail.get("item") if isinstance(detail, dict) else None
                item = item if isinstance(item, dict) else {}
                votes_raw = item.get("votes") if isinstance(item.get("votes"), dict) else {}
                data["feedback"] = {
                    "available": True,
                    "votes": {
                        key: int(votes_raw.get(key, 0) or 0)
                        for key in ("OQ", "刚好", "不行", "total")
                    },
                    "likeCount": int(item.get("likeCount", 0) or 0),
                    "commentCount": int(item.get("commentCount", 0) or 0),
                    "isLiked": bool(item.get("isLiked", False)),
                    "myVote": item.get("myVote"),
                    "fetched_at": detail.get("fetched_at") if isinstance(detail, dict) else None,
                }
                comments = detail.get("comments") if isinstance(detail, dict) else []
                data["comments"] = comments if isinstance(comments, list) else []
                data["comment_total"] = (
                    int(detail.get("comment_total") or len(data["comments"]))
                    if isinstance(detail, dict)
                    else len(data["comments"])
                )

            try:
                detail = vote_explore_service.get_submission_detail(user.id, record.site_submission_id)
                populate_feedback(detail)
            except AppError as exc:
                if exc.code in {"vote_session_required", "vote_session_expired"}:
                    ok, reason = _login_with_saved_hash(db, user.id, _settings())
                    if ok:
                        try:
                            detail = vote_explore_service.get_submission_detail(user.id, record.site_submission_id)
                            populate_feedback(detail)
                        except AppError as retry_exc:
                            data["feedback"] = {
                                "available": False,
                                "notice": retry_exc.message or "暂无法回读站点反馈",
                            }
                        except httpx.HTTPError:
                            data["feedback"] = {"available": False, "notice": "目标站点暂时不可用，请稍后重试"}
                    else:
                        data["feedback"] = {"available": False, "notice": reason or "暂无法回读站点反馈"}
                else:
                    data["feedback"] = {"available": False, "notice": exc.message or "暂无法回读站点反馈"}
            except httpx.HTTPError:
                data["feedback"] = {"available": False, "notice": "目标站点暂时不可用，请稍后重试"}
    return data


def list_my_submissions(
    db: Session,
    user: Any,
    refresh: bool = False,
    settings=None,
) -> dict[str, Any]:
    """按当前学生本地映射回读站点反馈；不可用时只给中文原因，不编造 0 值指标。"""

    settings = settings or _settings()
    records = list(
        db.scalars(
            select(VoteSubmissionRecord)
            .where(VoteSubmissionRecord.user_id == user.id)
            .order_by(VoteSubmissionRecord.created_at.desc(), VoteSubmissionRecord.id.desc())
        ).all()
    )
    now_iso = _utcnow().isoformat()
    if not records:
        return {"items": [], "total": 0, "feedback_notice": None, "fetched_at": now_iso}

    base = str(getattr(settings, "vote_explore_base_url", "") or "").strip().rstrip("/")
    enabled = bool(getattr(settings, "vote_explore_enabled", False) and base.startswith("https://"))
    feedbacks: dict[str, dict[str, Any]] = {}
    eligible: list[VoteSubmissionRecord] = []
    global_notice: str | None = None

    if not enabled:
        for rec in records:
            if rec.status == "forwarded" and rec.site_submission_id:
                feedbacks[rec.id] = _unavailable_feedback(
                    "vote_explore_disabled", "保研定位当前暂未开放，暂时无法回读投稿反馈"
                )
                global_notice = "保研定位当前暂未开放，暂时无法回读投稿反馈"
            else:
                feedbacks[rec.id] = _unavailable_feedback(
                    "record_not_forwarded", _record_not_forwarded_notice(rec.status)
                )
    else:
        for rec in records:
            if rec.status != "forwarded" or not rec.site_submission_id:
                feedbacks[rec.id] = _unavailable_feedback(
                    "record_not_forwarded", _record_not_forwarded_notice(rec.status)
                )
            elif rec.site_base_url != base:
                feedbacks[rec.id] = _unavailable_feedback(
                    "site_changed", "站点地址已变更，无法自动回读历史投稿反馈"
                )
                if global_notice is None:
                    global_notice = "站点地址已变更，无法自动回读历史投稿反馈"
            else:
                eligible.append(rec)

    if eligible:
        try:
            vote_explore_service.session_cookies_or_error(user.id, settings)
        except AppError as exc:
            reason = exc.code if exc.code in {"vote_session_required", "vote_session_expired"} else "upstream_error"
            notice = exc.message or "目标站点暂时不可用，请稍后重试"
            for rec in eligible:
                feedbacks[rec.id] = _unavailable_feedback(reason, notice)
            global_notice = notice
        else:
            try:
                listed = vote_explore_service.list_explore(
                    user.id, sort="time", settings=settings, refresh=refresh
                )
            except AppError as exc:
                reason = exc.code if exc.code in {"vote_session_required", "vote_session_expired"} else "upstream_error"
                notice = exc.message or "目标站点暂时不可用，请稍后重试"
                for rec in eligible:
                    feedbacks[rec.id] = _unavailable_feedback(reason, notice)
                global_notice = notice
            except httpx.HTTPError:
                notice = "目标站点暂时不可用，请稍后重试"
                for rec in eligible:
                    feedbacks[rec.id] = _unavailable_feedback("upstream_error", notice)
                global_notice = notice
            else:
                by_id: dict[int, dict[str, Any]] = {}
                for item in listed.get("items", []) if isinstance(listed, dict) else []:
                    if isinstance(item, dict) and isinstance(item.get("id"), int):
                        by_id[item["id"]] = item
                fetched_at = listed.get("fetched_at") if isinstance(listed, dict) else None
                if not isinstance(fetched_at, str) or not fetched_at:
                    fetched_at = now_iso
                missing_any = False
                for rec in eligible:
                    item = by_id.get(rec.site_submission_id) if rec.site_submission_id is not None else None
                    if item is None:
                        feedbacks[rec.id] = _unavailable_feedback(
                            "not_found_in_site_list",
                            "暂未在站点列表中查到该投稿，可能已被站点删除或尚未同步",
                        )
                        missing_any = True
                    else:
                        votes_raw = item.get("votes") if isinstance(item.get("votes"), dict) else {}
                        feedbacks[rec.id] = {
                            "available": True,
                            "votes": {
                                key: int(votes_raw.get(key, 0) or 0)
                                for key in ("OQ", "刚好", "不行", "total")
                            },
                            "likeCount": int(item.get("likeCount", 0) or 0),
                            "commentCount": int(item.get("commentCount", 0) or 0),
                            "isLiked": bool(item.get("isLiked", False)),
                            "myVote": item.get("myVote"),
                            "fetched_at": fetched_at,
                        }
                if missing_any and global_notice is None:
                    global_notice = "部分投稿暂未在站点列表中查到，可能已被站点删除或尚未同步"

    items: list[dict[str, Any]] = []
    for rec in records:
        entry = serialize_record(rec)
        entry["feedback"] = feedbacks.get(
            rec.id,
            _unavailable_feedback("record_not_forwarded", _record_not_forwarded_notice(rec.status)),
        )
        items.append(entry)
    return {
        "items": items,
        "total": len(items),
        "feedback_notice": global_notice,
        "fetched_at": now_iso,
    }


__all__ = [
    "ADAPTERS",
    "DisabledAdapter",
    "GenericJsonAdapter",
    "SUBMIT_NOT_CONFIGURED_MESSAGE",
    "VoteSubmissionAdapter",
    "create_and_forward_submission",
    "list_my_submissions",
    "serialize_record",
    "get_submission_detail_for_admin",
    "submit_create_availability",
    "_ALLOWED_ADAPTERS",
    "_adapter_override",
]
