"""运营控制台学生反馈管理接口（`/api/admin/feedback`，全部要求管理员 JWT `scope=admin`）。

- `GET /api/admin/feedback`：汇总全部学生反馈，支持状态/关键词筛选与分页；
- `PATCH /api/admin/feedback/{id}`：更新处理状态与管理员备注并写入审计 `feedback.update`。
未登录 401 `unauthorized`；学生 token 403 `admin_required`。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.deps import CurrentAdmin, DbSession
from app.core.errors import AppError
from app.services import audit_service, feedback_service

router = APIRouter(prefix="/admin/feedback", tags=["admin-feedback"])

_FEEDBACK_STATUS_LITERAL = Literal["pending", "in_progress", "resolved", "closed"]


class FeedbackUpdateInput(BaseModel):
    """管理员处理反馈请求模型：`status` 与 `admin_note` 至少提交一项。"""

    status: _FEEDBACK_STATUS_LITERAL | None = None
    admin_note: str | None = None


@router.get("")
def admin_list_feedback(
    admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = Query(None),
    q: str | None = Query(None),
):
    """运营控制台反馈汇总列表 `GET /api/admin/feedback`（需管理员）。

    支持页码分页、状态筛选与关键词（反馈内容/学生用户名/学号/姓名）检索；不返回密码哈希等敏感字段。
    """

    _ = admin
    normalized_status = status.strip() if isinstance(status, str) else status
    if normalized_status == "":
        normalized_status = None
    return feedback_service.list_admin_feedback(
        db,
        page=page,
        page_size=page_size,
        status=normalized_status or None,
        q=q,
    )


@router.patch("/{feedback_id}")
def admin_update_feedback(
    feedback_id: str,
    payload: FeedbackUpdateInput,
    admin: CurrentAdmin,
    db: DbSession,
):
    """更新反馈处理状态/管理员备注 `PATCH /api/admin/feedback/{id}`（需管理员）。

    至少提交 `status` 或 `admin_note` 之一；状态与备注均无实际变化时不更新、不写审计。
    更新成功后记录 `handled_at`、处理管理员与 `resolved_at` 规则，并写入审计 `feedback.update`。
    """

    fields_set = payload.model_fields_set
    if "status" in fields_set and payload.status is None:
        raise AppError(422, "validation_error", "处理状态不能为空")
    record, changed, old_status, note_changed = feedback_service.update_feedback(
        db,
        admin,
        feedback_id,
        status_provided="status" in fields_set,
        status=payload.status,
        note_provided="admin_note" in fields_set,
        admin_note=payload.admin_note,
    )
    if changed:
        audit_service.write_audit(
            db,
            audit_service.ACTION_FEEDBACK_UPDATE,
            actor_type="admin",
            actor_id=admin.id,
            actor_username=admin.username,
            target_type="feedback_record",
            target_id=record.id,
            detail={
                "old_status": old_status,
                "new_status": record.status,
                "note_changed": note_changed,
                "content_length": len(record.content),
            },
        )
        db.commit()
    return {"item": feedback_service.load_feedback_admin_item(db, record)}
