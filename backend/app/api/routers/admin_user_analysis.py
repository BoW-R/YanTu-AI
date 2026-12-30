"""运营控制台用户分析接口（前缀 `/api/admin/user-analysis`，仅管理员可访问，只读无外部请求）。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import CurrentAdmin, DbSession
from app.services import user_analysis_service

router = APIRouter(prefix="/admin/user-analysis", tags=["admin-user-analysis"])


@router.get("")
def user_analysis(
    _admin: CurrentAdmin,
    db: DbSession,
    period: str = Query(default="week", max_length=16),
    start_date: str | None = Query(default=None, max_length=32),
    end_date: str | None = Query(default=None, max_length=32),
    college: str | None = Query(default=None, max_length=128),
    sort: str = Query(default="desc", max_length=8),
    limit: int = Query(default=10, ge=1, le=50),
    include_unknown: bool = Query(default=True),
):
    """获取用户分析快照 `GET /api/admin/user-analysis`。

    支持周期预设（day/week/month）或自定义起止日期（1-90 天）、学院筛选、排行方向与条数；
    响应仅包含统计与安全字段（用户名、姓名、学号、学院、专业），不返回密码哈希、令牌或聊天正文。
    """

    return user_analysis_service.build_user_analysis(
        db,
        period=period,
        start_date=start_date,
        end_date=end_date,
        college=college,
        sort=sort,
        limit=limit,
        include_unknown=include_unknown,
    )
