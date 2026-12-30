"""首页配置路由与公共元信息。"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import DbSession, ProfileRequiredUser
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.services import progress_service
from app.services.common import snapshot_at
from app.services.home_content import QUICK_CAPABILITIES, QUICK_ENTRIES, QUICK_PROMPTS, WELCOME
from app.llm.factory import is_llm_configured

router = APIRouter(tags=["home"])


@router.get("/home")
def home(user: ProfileRequiredUser, db: DbSession):
    """首页配置接口 `GET /api/home`（需登录）。


    响应包含欢迎语 `welcome`、六个快捷入口 `quick_entries`、十个快捷提问 `quick_prompts`、当前用户进度 `progress`，
    以及 `meta{llm_configured, degraded, notice, data_snapshot_at, current_year}`；未配置模型时 `degraded=true` 并给出本地知识模式提示。
    """

    settings = get_settings()
    progress = progress_service.get_progress_payload(db, user.id)
    return {
        "welcome": WELCOME,
        "quick_entries": QUICK_ENTRIES,
        "quick_prompts": QUICK_PROMPTS,
        "progress": progress,
        "meta": {
            "llm_configured": is_llm_configured(settings),
            "degraded": not is_llm_configured(settings),
            "notice": None if is_llm_configured(settings) else "当前使用本地资料分析模式。",
            "data_snapshot_at": snapshot_at(),
            "current_year": settings.resolved_current_year,
        },
    }


@router.get("/meta")
def public_meta():
    """公开元信息接口 `GET /api/meta`（无需登录）。


    返回应用名称/版本、模型是否配置、数据快照时间、五项能力说明、快捷入口与快捷提问数量；不含任何密钥或用户数据。
    """

    settings = get_settings()
    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "llm_configured": is_llm_configured(settings),
        "data_snapshot_at": snapshot_at(),
        "quick_capabilities": QUICK_CAPABILITIES,
        "quick_entries": QUICK_ENTRIES,
        "quick_prompt_count": len(QUICK_PROMPTS),
    }
