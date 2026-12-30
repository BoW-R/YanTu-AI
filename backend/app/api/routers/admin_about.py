"""运营控制台关于页管理接口（`/api/admin/about`，全部要求管理员 JWT `scope=admin`）。

- `GET /api/admin/about`：读取文案与两类二维码图片；
- `PUT /api/admin/about`：更新打赏说明文案；
- `POST /api/admin/about/assets/{slot}`：上传/替换收款码或社群群聊二维码（单文件 ≤5MB，仅 PNG/JPEG/WebP）；
- `DELETE /api/admin/about/assets/{slot}`：移除指定图片。
所有写操作写入审计日志，detail 不含图片二进制、文件路径或凭证。
"""
from __future__ import annotations

from fastapi import APIRouter, File, Response, UploadFile
from pydantic import BaseModel

from app.api.deps import CurrentAdmin, DbSession
from app.core.errors import AppError
from app.services import about_service

router = APIRouter(prefix="/admin/about", tags=["admin-about"])


class AboutTextInput(BaseModel):
    """更新打赏说明文案请求模型；去空白后 1–2000 字由服务层校验。"""

    donation_text: str


@router.get("")
def admin_get_about(response: Response, admin: CurrentAdmin, db: DbSession):
    """读取关于页管理内容 `GET /api/admin/about`（需管理员）。"""

    _ = admin
    response.headers["Cache-Control"] = "no-store"
    return {"item": about_service.serialize_about(db, include_admin=True)}


@router.put("")
def admin_update_about(payload: AboutTextInput, response: Response, admin: CurrentAdmin, db: DbSession):
    """更新打赏说明文案 `PUT /api/admin/about`（需管理员），写审计 `about.update`。"""

    response.headers["Cache-Control"] = "no-store"
    about_service.update_donation_text(db, admin, payload.donation_text)
    db.commit()
    return {"item": about_service.serialize_about(db, include_admin=True)}


@router.post("/assets/{slot}")
async def admin_upload_about_asset(
    slot: str,
    response: Response,
    admin: CurrentAdmin,
    db: DbSession,
    file: UploadFile = File(...),
):
    """上传/替换关于页图片 `POST /api/admin/about/assets/{slot}`（需管理员）。

    仅支持 `payment_qr` / `community_qr` 槽位；流式分块读取并限制单文件 ≤5MB；
    以文件魔数判定 PNG/JPEG/WebP，拒绝其他类型与空文件；写审计 `about.asset_upload`。
    """

    response.headers["Cache-Control"] = "no-store"
    about_service.validate_slot(slot)
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > about_service.MAX_ABOUT_IMAGE_BYTES:
                raise AppError(413, "file_too_large", "图片文件不能超过 5MB")
            chunks.append(chunk)
    finally:
        await file.close()

    record, old_filename = about_service.save_asset(db, admin, slot, b"".join(chunks))
    new_filename = getattr(record, f"{slot}_filename", None)
    try:
        db.commit()
    except Exception:
        db.rollback()
        # 提交失败时清理新版本文件，保持旧元数据与旧文件可用
        about_service.cleanup_replaced_asset(new_filename)
        raise
    about_service.cleanup_replaced_asset(old_filename)
    return {"item": about_service.serialize_about(db, include_admin=True)}


@router.delete("/assets/{slot}")
def admin_delete_about_asset(slot: str, response: Response, admin: CurrentAdmin, db: DbSession):
    """移除关于页图片 `DELETE /api/admin/about/assets/{slot}`（需管理员）。

    槽位当前无图返回 404 `about_asset_not_found`；成功后清空元数据、写审计 `about.asset_delete`
    并在提交后清理文件。
    """

    response.headers["Cache-Control"] = "no-store"
    record, old_filename = about_service.delete_asset(db, admin, slot)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    about_service.cleanup_replaced_asset(old_filename)
    return {"item": about_service.serialize_about(db, include_admin=True), "removed": True}
