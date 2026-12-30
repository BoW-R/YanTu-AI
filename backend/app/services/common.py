"""业务服务公共工具：meta 组装、服务留痕、档案摘要。"""
from __future__ import annotations

from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.db.models import ServiceRun, StudentProfile
from app.knowledge.loader import get_loader
from app.llm.base import LLMResult
from app.prompts import NOT_CONFIGURED_NOTICE


def snapshot_at() -> str:
    """返回知识库 manifest 的快照时间，缺失时返回 `local-snapshot`。"""

    loader = get_loader()
    return loader.snapshot_at() or "local-snapshot"


def meta_from_result(
    result: LLMResult | None,
    *,
    truncated_context: bool = False,
    credibility_adjusted: bool = False,
) -> dict[str, Any]:
    """组装服务响应统一 `meta`：provider/model/degraded/fallback_reason/notice/data_snapshot_at/truncated_context，

    result 为空时按未配置降级处理；可选记录 credibility_adjusted。
    """

    if result is None:
        result = LLMResult(
            content="",
            provider="fallback",
            model=None,
            degraded=True,
            fallback_reason="not_configured",
            notice=NOT_CONFIGURED_NOTICE,
        )
    meta: dict[str, Any] = {
        "provider": result.provider,
        "model": result.model,
        "degraded": bool(result.degraded),
        "fallback_reason": result.fallback_reason,
        "notice": result.notice,
        "data_snapshot_at": snapshot_at(),
        "truncated_context": bool(truncated_context or result.truncated_context),
    }
    if credibility_adjusted:
        meta["credibility_adjusted"] = True
    return meta


def profile_to_dict(profile: StudentProfile | None) -> dict[str, Any] | None:
    """将 StudentProfile ORM 转为普通字典，列表字段归一化为列表并补充 updated_at，供模板与响应使用。"""

    if profile is None:
        return None
    keys = [
        "undergrad_school", "college", "major", "grade", "enrollment_year", "gpa", "gpa_scale",
        "rank_percent", "rank_text", "cet4", "cet6", "research_experiences", "publications",
        "competitions", "projects_internships", "interests", "target_schools", "target_regions",
        "extra_notes",
    ]
    data: dict[str, Any] = {}
    for key in keys:
        value = getattr(profile, key)
        if key in {"research_experiences", "publications", "competitions", "projects_internships", "interests", "target_schools", "target_regions"}:
            data[key] = list(value or [])
        else:
            data[key] = value
    data["updated_at"] = profile.updated_at.isoformat() if profile.updated_at else None
    return data


def save_service_run(
    db: Session,
    user_id: str,
    service: str,
    request: dict[str, Any],
    response: dict[str, Any],
) -> str:
    """将服务请求与响应 JSON 编码后写入 `service_runs` 表留痕（按 user_id 归属），提交事务并返回运行记录 id。"""

    run = ServiceRun(
        user_id=user_id,
        service=service,
        request=jsonable_encoder(request),
        response=jsonable_encoder(response),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run.id
