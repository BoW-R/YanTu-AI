"""定位求助发布路由（`/api/positioning-help`，均需登录学生，记录按 user_id 隔离）。

流程：站点信息与模式 → 创建草稿预览（不外部提交）→ 显式确认（manual 模式返回跳转入口与“未自动提交”指引；
api 模式仅在已核实并配置公开接口时调用）→ 我的发布记录 → 人工回执补录。
所有响应中的备注与联系方式经脱敏，审计记录覆盖预览/确认/结果/回执。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DbSession, ProfileRequiredUser
from app.core.errors import AppError
from app.db.models import PublishRecord
from app.services import audit_service, help_publish_service

router = APIRouter(prefix="/positioning-help", tags=["positioning-help"])


class DraftInput(BaseModel):
    """创建发布草稿请求模型：标题 1-120 字、正文 1-4000 字、可选备注 <=500 字。"""

    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=4000)
    contact_note: str | None = Field(default=None, max_length=500)


class ConfirmInput(BaseModel):
    """确认发布请求模型：`confirm` 必须显式传 true 才会进入发布流程（防止误提交）。"""

    confirm: bool = False


class ReceiptInput(BaseModel):
    """人工发布回执请求模型：外部链接、回执编号、备注三者至少填写一项。"""

    external_url: str | None = Field(default=None, max_length=500)
    receipt_code: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=500)


@router.get("/site-info")
def get_site_info(user: ProfileRequiredUser):
    """站点信息接口 `GET /api/positioning-help/site-info`（需登录学生）。

    返回目标站点 URL、接入模式（manual/api/disabled）、`auto_submit`、探测时间与能力依据摘要、操作指引与免责声明；
    manual 模式下明确说明“本平台不会自动提交，需在目标站点人工完成”。
    """

    _ = user
    return help_publish_service.site_info()


@router.post("/drafts", status_code=201)
def create_draft(payload: DraftInput, user: ProfileRequiredUser, db: DbSession):
    """创建草稿并返回发布前预览 `POST /api/positioning-help/drafts`（需登录学生，201）。

    请求体 `DraftInput{title, content, contact_note?}`；仅保存草稿与生成预览（含敏感信息提醒、模式与指引），
    **不发起任何外部请求**；写入审计 `publish.preview`。
    """

    record, preview = help_publish_service.create_draft(
        db,
        user,
        title=payload.title,
        content=payload.content,
        contact_note=payload.contact_note,
    )
    audit_service.write_audit(
        db,
        audit_service.ACTION_PUBLISH_PREVIEW,
        actor_type="user",
        actor_id=user.id,
        actor_username=user.username,
        target_type="publish_record",
        target_id=record.id,
        detail={"mode": record.mode, "title": record.title, "content_summary": help_publish_service.content_summary(record.content)},
    )
    db.commit()
    return preview


@router.post("/drafts/{record_id}/confirm")
def confirm_draft(record_id: str, payload: ConfirmInput, user: ProfileRequiredUser, db: DbSession):
    """确认发布草稿 `POST /api/positioning-help/drafts/{id}/confirm`（需登录学生，仅本人）。

    请求体 `ConfirmInput{confirm: true}`；非本人或不存在返回 404；已确认返回 409 `already_confirmed`；
    manual 模式仅返回跳转入口、可复制内容与“未自动提交”说明（状态 manual_pending），不请求外部站点；
    api 模式调用已核实接口并记录成功/失败结果。写入审计 `publish.confirm`。
    """

    result = help_publish_service.confirm_draft(db, user, record_id, confirm=payload.confirm)
    record = result.get("record") or {}
    audit_service.write_audit(
        db,
        audit_service.ACTION_PUBLISH_CONFIRM,
        actor_type="user",
        actor_id=user.id,
        actor_username=user.username,
        target_type="publish_record",
        target_id=record_id,
        detail={
            "result": result.get("result"),
            "mode": record.get("mode"),
            "status": record.get("status"),
            "auto_submitted": result.get("auto_submitted"),
            "content_summary": record.get("content_summary"),
            "receipt_code": record.get("receipt_code"),
        },
    )
    db.commit()
    return result


@router.get("/records")
def list_my_records(user: ProfileRequiredUser, db: DbSession):
    """我的发布记录列表 `GET /api/positioning-help/records`（需登录学生，按 user_id 隔离）。

    返回当前用户全部发布记录（含时间、内容摘要、模式、状态、外部链接/回执与结果说明），不包含其他用户记录。
    """

    rows = db.scalars(
        select(PublishRecord)
        .where(PublishRecord.user_id == user.id)
        .order_by(PublishRecord.created_at.desc())
    ).all()
    items = [help_publish_service.serialize_record(row) for row in rows]
    return {"items": items, "total": len(items)}


@router.get("/records/{record_id}")
def get_my_record(record_id: str, user: ProfileRequiredUser, db: DbSession):
    """我的发布记录详情 `GET /api/positioning-help/records/{id}`（需登录学生，仅本人，否则 404）。"""

    record = db.get(PublishRecord, record_id)
    if record is None or record.user_id != user.id:
        raise AppError(404, "publish_record_not_found", "发布记录不存在")
    return {"item": help_publish_service.serialize_record(record, include_content=True)}


@router.post("/records/{record_id}/receipt")
def add_receipt(record_id: str, payload: ReceiptInput, user: ProfileRequiredUser, db: DbSession):
    """补录人工发布回执 `POST /api/positioning-help/records/{id}/receipt`（需登录学生，仅本人）。

    仅 `manual_redirect` 模式且状态为 `manual_pending`/`failed` 时允许；URL 仅接受 http/https；
    成功后状态转 `recorded_manual` 并记录回执时间，**不宣称系统自动发布成功**；写入审计 `publish.receipt`。
    """

    record = help_publish_service.record_receipt(
        db,
        user,
        record_id,
        external_url=payload.external_url,
        receipt_code=payload.receipt_code,
        note=payload.note,
    )
    audit_service.write_audit(
        db,
        audit_service.ACTION_PUBLISH_RECEIPT,
        actor_type="user",
        actor_id=user.id,
        actor_username=user.username,
        target_type="publish_record",
        target_id=record.id,
        detail={
            "status": record.status,
            "content_summary": help_publish_service.content_summary(record.content),
            "external_url": record.external_url,
            "receipt_code": record.receipt_code,
        },
    )
    db.commit()
    return {"item": help_publish_service.serialize_record(record, include_content=True)}
