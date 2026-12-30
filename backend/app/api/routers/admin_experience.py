"""运营控制台经验分析（经验链接）管理接口：列表、详情、新建、编辑与软下架。

复用 `experience_link_service` 的文件存储与共享写锁；同步入口继续复用 `/api/admin/crawl/experience-links/*`。
所有写操作写入审计 `experience_link.create/update/delete`。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin, DbSession
from app.services import audit_service, experience_link_service

router = APIRouter(prefix="/admin", tags=["admin"])

_EXPERIENCE_STATUS = Literal["visible", "hidden", "offline"]


class ExperienceLinkCreateInput(BaseModel):
    """经验链接新建请求模型。"""

    title: str = Field(min_length=1, max_length=250)
    url: str = Field(min_length=1, max_length=1000)
    summary: str | None = Field(default=None, max_length=4000)
    source_name: str | None = Field(default=None, max_length=200)
    source_url: str | None = Field(default=None, max_length=1000)
    source_note: str | None = Field(default=None, max_length=1000)
    confidence_note: str | None = Field(default=None, max_length=1000)
    link_label: str | None = Field(default=None, max_length=200)
    updated_date: str | None = Field(default=None, max_length=32)
    tags: list[str] = Field(default_factory=list)
    display_status: _EXPERIENCE_STATUS = "visible"


class ExperienceLinkUpdateInput(BaseModel):
    """经验链接编辑请求模型：全部字段可选，仅更新传入字段。"""

    title: str | None = Field(default=None, min_length=1, max_length=250)
    url: str | None = Field(default=None, max_length=1000)
    summary: str | None = Field(default=None, max_length=4000)
    source_name: str | None = Field(default=None, max_length=200)
    source_url: str | None = Field(default=None, max_length=1000)
    source_note: str | None = Field(default=None, max_length=1000)
    confidence_note: str | None = Field(default=None, max_length=1000)
    link_label: str | None = Field(default=None, max_length=200)
    updated_date: str | None = Field(default=None, max_length=32)
    tags: list[str] | None = None
    display_status: _EXPERIENCE_STATUS | None = None


@router.get("/experience-links")
def admin_list_experience_links(
    admin: CurrentAdmin,
    q: str | None = Query(default=None, max_length=200),
    status: str | None = Query(default=None, max_length=16),
    display_status: str | None = Query(default=None, max_length=16),
    tag: str | None = Query(default=None, max_length=64),
    source: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """经验链接分页列表（含隐藏/下架条目，需管理员）。"""

    _ = admin
    return experience_link_service.list_admin_items(
        q=q,
        status=status,
        display_status=display_status,
        tag=tag,
        source=source,
        page=page,
        page_size=page_size,
    )


@router.post("/experience-links", status_code=201)
def admin_create_experience_link(payload: ExperienceLinkCreateInput, admin: CurrentAdmin, db: DbSession):
    """新建经验链接（需管理员，201；URL 重复 409）。"""

    item = experience_link_service.create_item(payload.model_dump(), admin_username=admin.username)
    audit_service.write_audit(
        db,
        audit_service.ACTION_EXPERIENCE_LINK_CREATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="experience_link",
        target_id=str(item.get("id") or ""),
        detail={"title": item.get("title"), "url": item.get("url"), "display_status": item.get("display_status")},
    )
    db.commit()
    return {"item": item}


@router.get("/experience-links/{link_id}")
def admin_get_experience_link(link_id: str, admin: CurrentAdmin):
    """经验链接详情（需管理员，不存在 404）。"""

    _ = admin
    return {"item": experience_link_service.get_item(link_id)}


@router.patch("/experience-links/{link_id}")
def admin_update_experience_link(
    link_id: str,
    payload: ExperienceLinkUpdateInput,
    admin: CurrentAdmin,
    db: DbSession,
):
    """编辑经验链接（需管理员；设置 manual_override，写审计）。"""

    raw = payload.model_dump(exclude_unset=True)
    item = experience_link_service.update_item(link_id, raw, admin_username=admin.username)
    audit_service.write_audit(
        db,
        audit_service.ACTION_EXPERIENCE_LINK_UPDATE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="experience_link",
        target_id=link_id,
        detail={"title": item.get("title"), "changed": sorted(raw.keys()), "display_status": item.get("display_status")},
    )
    db.commit()
    return {"item": item}


@router.delete("/experience-links/{link_id}")
def admin_delete_experience_link(link_id: str, admin: CurrentAdmin, db: DbSession):
    """软下架经验链接（需管理员）：置 offline，不物理删除；写审计。"""

    item = experience_link_service.offline_item(link_id, admin_username=admin.username)
    audit_service.write_audit(
        db,
        audit_service.ACTION_EXPERIENCE_LINK_DELETE,
        actor_type="admin",
        actor_id=admin.id,
        actor_username=admin.username,
        target_type="experience_link",
        target_id=link_id,
        detail={"title": item.get("title"), "soft_delete": True},
    )
    db.commit()
    return {"ok": True, "id": link_id, "display_status": "offline", "item": item}
