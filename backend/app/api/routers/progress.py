"""保研进度路由：六项进度查询/更新、清单勾选与材料上传下载删除。"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse, Response

from app.api.deps import DbSession, ProfileRequiredUser
from app.core.errors import AppError
from app.schemas import ProgressChecklistInput, ProgressUpdateInput
from app.services import progress_service

router = APIRouter(prefix="/progress", tags=["progress"])


@router.get("")
def get_progress(user: ProfileRequiredUser, db: DbSession):
    """获取当前用户保研进度 `GET /api/progress`（需登录）。

    返回六个固定进度项 `{items, completed, total}`，并附带每项阶段指引、可勾选清单与材料元数据；
    缺失项会自动补齐为未开始，按 `user.id` 隔离。
    """

    return progress_service.get_progress_payload(db, user.id)


@router.patch("/{key}")
def patch_progress(key: str, payload: ProgressUpdateInput, user: ProfileRequiredUser, db: DbSession):
    """手动更新进度项 `PATCH /api/progress/{key}`（需登录）。

    请求体 `ProgressUpdateInput{status?, summary?, checklist_state?}`；未知 key 返回 404 `progress_not_found`，
    非法状态返回 422 `invalid_status`；手动设置优先且不会被自动联动降级。返回更新后的进度项。
    """

    return progress_service.update_progress(db, user.id, key, payload.status, payload.summary, payload.checklist_state)


@router.put("/{key}/checklist")
def put_progress_checklist(key: str, payload: ProgressChecklistInput, user: ProfileRequiredUser, db: DbSession):
    """合并更新清单勾选 `PUT /api/progress/{key}/checklist`（需登录）；非法清单项 422。"""

    return progress_service.update_checklist(db, user.id, key, payload.checked)


@router.post("/{key}/materials", status_code=201)
async def upload_progress_material(
    key: str,
    user: ProfileRequiredUser,
    db: DbSession,
    slot: str = Form(...),
    file: UploadFile = File(...),
    note: str = Form(default=""),
):
    """上传进度材料 `POST /api/progress/{key}/materials`（需登录，multipart）。

    文件限制：单文件 ≤10MB、每用户总量 ≤100MB、每槽位最多 5 个；扩展名、MIME 与魔数需一致。
    材料仅所属用户可下载/删除。
    """

    if not file.filename:
        raise AppError(422, "missing_filename", "请选择要上传的文件")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > progress_service.MAX_PROGRESS_FILE_BYTES:
            await file.close()
            raise AppError(413, "file_too_large", "单个文件不能超过 10MB")
        chunks.append(chunk)
    await file.close()
    material = progress_service.save_material(
        db,
        user.id,
        key,
        slot=slot,
        filename=file.filename,
        mime_type=file.content_type or "",
        data=b"".join(chunks),
        note=note,
    )
    return {"item": material, "progress": progress_service.get_progress_payload(db, user.id)}


@router.get("/materials/{material_id}/download")
def download_progress_material(material_id: str, user: ProfileRequiredUser, db: DbSession):
    """下载本人进度材料 `GET /api/progress/materials/{id}/download`；非本人或不存在统一 404。"""

    material = progress_service.get_owned_material(db, user.id, material_id)
    path = progress_service.material_file_path(material)
    return FileResponse(
        path,
        media_type=material.mime_type,
        filename=material.original_filename,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/materials/{material_id}/preview")
def preview_progress_material(material_id: str, user: ProfileRequiredUser, db: DbSession):
    """预览本人上传的个人简历 `GET /api/progress/materials/{id}/preview`（需登录）。

    PDF/图片以内联方式返回，DOCX/DOC 返回提取文本；非本人或不存在统一 404。
    """

    material = progress_service.get_owned_material(db, user.id, material_id)
    path, mime_or_text, kind = progress_service.preview_material(db, user.id, material_id)
    safe_name = quote(material.original_filename or "resume")
    headers = {
        "Content-Disposition": f"inline; filename*=UTF-8''{safe_name}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if kind == "file" and path is not None:
        return FileResponse(path, media_type=mime_or_text, headers=headers)
    return Response(content=mime_or_text, media_type="text/plain; charset=utf-8", headers=headers)


@router.delete("/materials/{material_id}")
def delete_progress_material(material_id: str, user: ProfileRequiredUser, db: DbSession):
    """删除本人进度材料 `DELETE /api/progress/materials/{id}`；软删除并清理文件，非本人 404。"""

    return progress_service.delete_material(db, user.id, material_id)
