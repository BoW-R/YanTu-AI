"""学生反馈接口（`/api/feedback`，均需登录且已补齐学籍的学生）。

- `POST /api/feedback`：提交文字反馈并写入服务器，默认状态 `pending`；
- `GET /api/feedback/mine`：仅返回当前登录学生本人的全部反馈与处理进度，按 user_id 隔离。
"""
from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel

from app.api.deps import DbSession, ProfileRequiredUser
from app.core.errors import AppError
from app.services import audit_service, feedback_service

router = APIRouter(prefix="/feedback", tags=["feedback"])


class FeedbackCreateInput(BaseModel):
    """提交反馈请求模型：仅接收反馈正文，状态由服务端固定为 pending，不接受客户端指定状态。"""

    content: str


@router.post("/with-image", status_code=201, include_in_schema=False)
async def create_feedback_with_image(
    user: ProfileRequiredUser,
    db: DbSession,
    content: str = Form(...),
    images: list[UploadFile] | None = File(default=None),
):
    """提交学生反馈 `POST /api/feedback/with-image`（需登录学生，201，multipart/form-data）。

    可附带 0-3 张图片（PNG/JPEG/WebP/GIF，单张 ≤5MB）。服务端校验并去空白后保存正文，
    默认状态 `pending`；图片保存到数据库同目录 uploads/feedback/<user_id>，不暴露服务器路径；
    写入审计 `feedback.create`（仅记录长度与图片数量，不记录正文与图片内容）。
    """

    normalized_preview = feedback_service.normalize_content(content)
    image_meta: list[dict] = []
    total_size = 0
    if images:
        if len(images) > feedback_service.MAX_FEEDBACK_IMAGES:
            raise AppError(422, "too_many_images", "最多上传 3 张图片")
        for upload in images:
            data = await upload.read(feedback_service.MAX_FEEDBACK_IMAGE_BYTES + 1)
            total_size += len(data)
            if total_size > feedback_service.MAX_FEEDBACK_IMAGE_TOTAL_BYTES:
                raise AppError(413, "file_too_large", "图片总大小不能超过 12MB")
            image_meta.append(
                feedback_service.save_feedback_image(user.id, data, original_name=upload.filename)
            )
    record = feedback_service.create_feedback(db, user, normalized_preview, images=image_meta)
    audit_service.write_audit(
        db,
        audit_service.ACTION_FEEDBACK_CREATE,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        target_type="feedback_record",
        target_id=record.id,
        detail={"status": record.status, "content_length": len(record.content), "image_count": len(record.images or [])},
    )
    db.commit()
    return {"item": feedback_service.serialize_feedback(record)}


@router.post("", status_code=201)
def create_feedback(payload: FeedbackCreateInput, user: ProfileRequiredUser, db: DbSession):
    """提交学生反馈 `POST /api/feedback`（JSON，文字反馈，无图片），保持现有调用方兼容。"""

    record = feedback_service.create_feedback(db, user, payload.content)
    audit_service.write_audit(
        db,
        audit_service.ACTION_FEEDBACK_CREATE,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        target_type="feedback_record",
        target_id=record.id,
        detail={"status": record.status, "content_length": len(record.content), "image_count": 0},
    )
    db.commit()
    return {"item": feedback_service.serialize_feedback(record)}


@router.get("/mine")
def list_my_feedback(user: ProfileRequiredUser, db: DbSession):
    """查询本人反馈列表 `GET /api/feedback/mine`（需登录学生，按 user_id 隔离，按提交时间倒序）。"""

    rows = feedback_service.list_my_feedback(db, user)
    items = [feedback_service.serialize_feedback(row) for row in rows]
    return {"items": items, "total": len(items)}
