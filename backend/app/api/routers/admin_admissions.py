"""运营控制台保研信息网名录一键拉取接口（全部要求管理员 JWT，响应不含任何凭证）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentAdmin, DbSession
from app.core.errors import AppError
from app.services import admissions_service, audit_service, credential_service

router = APIRouter(prefix="/admin/admissions", tags=["admin-admissions"])

_FORBIDDEN_KEYS = {"username", "password", "cookie", "token", "hash", "secret", "credential", "authorization"}


class PullRequestInput(BaseModel):
    """一键拉取请求：仅允许 max_items，出现任何凭证/敏感字段一律拒绝。"""

    model_config = ConfigDict(extra="allow")

    max_items: int | None = Field(default=None, ge=1, le=10000)


def _reject_secret_fields(raw: dict[str, Any]) -> None:
    for key in raw.keys():
        normalized = str(key).lower().replace("_", "").replace("-", "")
        if any(marker in normalized for marker in _FORBIDDEN_KEYS):
            raise AppError(
                422,
                "secret_field_not_allowed",
                "一键拉取请求不允许携带账号、密码、Cookie、Token 或 Hash 字段；凭证请在运行配置中设置",
            )
    unknown = [key for key in raw if key != "max_items"]
    if unknown:
        raise AppError(422, "validation_error", "一键拉取请求仅支持 max_items 参数")


@router.get("/pull-meta")
def get_admissions_pull_meta(_admin: CurrentAdmin, db: DbSession):
    """名录拉取状态 `GET /api/admin/admissions/pull-meta`：仅返回配置状态与最近拉取摘要。"""

    return admissions_service.pull_meta(db)


@router.post("/pull", status_code=202)
def trigger_admissions_pull(
    payload: PullRequestInput,
    admin: CurrentAdmin,
    db: DbSession,
    background_tasks: BackgroundTasks,
):
    """触发保研信息网名录一键拉取 `POST /api/admin/admissions/pull`（202 + 后台执行）。"""

    raw = payload.model_dump(exclude_unset=True)
    _reject_secret_fields(raw)
    creds = credential_service.load_baoyanwang_credentials()
    configured = bool((creds.get("cookie") or "").strip() or (creds.get("username") and creds.get("password")))
    creds.clear()
    if not configured:
        raise AppError(400, "baoyanwang_credential_missing", "请先在运行配置中设置保研网账号密码或 Cookie")
    if not admissions_service._acquire_pull_lock():
        raise AppError(409, "admission_pull_in_progress", "名录拉取正在进行中，请稍候")
    try:
        run = admissions_service.create_pull_run(db, operator_admin_id=admin.id)
    except Exception:
        admissions_service._release_pull_lock()
        raise
    audit_service.write_audit(
        db,
        audit_service.ACTION_ADMISSION_PULL_START,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="admission_pull_run",
        target_id=run.id,
        detail={"run_id": run.id},
    )
    db.commit()
    background_tasks.add_task(
        admissions_service.execute_pull_run, run.id, max_items=payload.max_items
    )
    return {"run_id": run.id, "status": "running"}


@router.get("/pull-runs")
def list_admissions_pull_runs(
    _admin: CurrentAdmin,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """最近拉取记录 `GET /api/admin/admissions/pull-runs`（脱敏摘要与错误提示）。"""

    return admissions_service.list_pull_runs(db, page=page, page_size=page_size)


@router.get("/pull-runs/{run_id}")
def get_admissions_pull_run(run_id: str, _admin: CurrentAdmin, db: DbSession):
    """单条拉取状态 `GET /api/admin/admissions/pull-runs/{run_id}`，供前端轮询。"""

    from app.db.models import AdmissionPullRun

    run = db.get(AdmissionPullRun, run_id)
    if run is None:
        raise AppError(404, "pull_run_not_found", "拉取记录不存在")
    return {"run": admissions_service.serialize_pull_run(run)}
