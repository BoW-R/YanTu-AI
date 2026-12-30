"""夏令营/预推免名录公开检索路由（挂载于 `/api/admissions`）。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import DbSession
from app.services import admissions_service

router = APIRouter(prefix="/admissions", tags=["admissions"])


@router.get("/notices")
def list_admission_notices(
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    type: str | None = Query(default=None, max_length=24),
    school: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
    major: str | None = Query(default=None, max_length=128),
    year: int | None = Query(default=None, ge=2000, le=2100),
    deadline_after: str | None = Query(default=None, max_length=32),
    school_tier: str | None = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """公开名录与检索 `GET /api/admissions/notices`：列出已发布名录并支持关键词/院校/类型/年份/截止时间筛选分页。"""

    return admissions_service.list_notices(
        db,
        q=q,
        type=type,
        school=school,
        college=college,
        major=major,
        year=year,
        deadline_after=deadline_after,
        school_tier=school_tier,
        page=page,
        page_size=page_size,
    )
