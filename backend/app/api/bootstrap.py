"""应用启动引导（不发起任何外部网络请求）：管理员、默认保研网数据源、招生名录迁移与私人评价链接种子。

飞书自动同步已下线：启动时不再登记飞书多维表格/云文档默认数据源，历史飞书配置与条目只读保留。
旧公开精选链接按既定规则幂等重分类后，精选链接模块仅承载私人评价链接（默认种子为空清单）。
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.db.models import KnowledgeSource, SyncTask, utcnow
from app.services import admin_service, admissions_service, curated_link_service, mentor_review_service

logger = logging.getLogger("yantu.bootstrap")

_BAOYANWANG_ENV_KEYS = [
    "BAOYANWANG_COOKIE",
    "BAOYANWANG_USERNAME",
    "BAOYANWANG_PASSWORD",
    "BAOYANWANG_CONFIG_FILE",
]


def _ensure_source(
    db: Session,
    *,
    name: str,
    source_type: str,
    url: str,
    credential_env_keys: list[str],
    sync_enabled: bool,
    interval_minutes: int,
) -> KnowledgeSource:
    """按 (source_type, url) 幂等登记数据源，确保每个数据源存在默认同步任务。"""

    existing = db.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.source_type == source_type,
            KnowledgeSource.url == url,
        )
    )
    now = utcnow()
    interval = max(5, int(interval_minutes or 360))
    trigger_mode = "scheduled" if sync_enabled else "manual"
    if existing is None:
        source = KnowledgeSource(
            name=name,
            source_type=source_type,
            url=url,
            config={},
            credential_env_keys=credential_env_keys,
            enabled=True,
            display_status="visible",
            sync_enabled=sync_enabled,
            interval_minutes=interval,
            default_credibility="pending_verification",
        )
        db.add(source)
        db.flush()
        task = SyncTask(
            source_id=source.id,
            name=f"{name} 默认同步任务",
            enabled=True,
            trigger_mode=trigger_mode,
            interval_minutes=interval,
            next_run_at=(now + timedelta(minutes=interval)) if trigger_mode == "scheduled" else None,
        )
        db.add(task)
        logger.info("已登记默认数据源「%s」(%s)", name, source_type)
        return source

    task = db.scalar(select(SyncTask).where(SyncTask.source_id == existing.id))
    if task is None:
        db.add(
            SyncTask(
                source_id=existing.id,
                name=f"{existing.name} 默认同步任务",
                enabled=True,
                trigger_mode="scheduled" if existing.sync_enabled else "manual",
                interval_minutes=max(5, existing.interval_minutes or interval),
                next_run_at=(now + timedelta(minutes=max(5, existing.interval_minutes or interval)))
                if existing.sync_enabled
                else None,
            )
        )
    return existing


def bootstrap_defaults(db: Session) -> None:
    """启动引导入口：管理员、默认保研网数据源、招生名录迁移、旧链接重分类与私人评价种子（幂等、不联网）。"""

    settings = get_settings()
    admin_service.bootstrap_admin(db)

    base_url = (settings.baoyanwang_base_url or "").strip()
    if base_url:
        interval = settings.baoyanwang_sync_interval_minutes
        if not isinstance(interval, int) or interval < 5:
            interval = 1440
        _ensure_source(
            db,
            name="保研网更新",
            source_type="baoyanwang",
            url=base_url,
            credential_env_keys=_BAOYANWANG_ENV_KEYS,
            sync_enabled=bool(settings.baoyanwang_sync_enabled),
            interval_minutes=interval,
        )

    # 导师评价网：始终登记为可管理的正式数据源，一键更新优先使用运行时采集（如已配置），否则刷新内置脱敏快照
    daoshipingjia_url = (settings.daoshipingjia_base_url or "").strip()
    if daoshipingjia_url:
        interval = settings.daoshipingjia_sync_interval_minutes
        if not isinstance(interval, int) or interval < 5:
            interval = 1440
        _ensure_source(
            db,
            name="导师评价网",
            source_type="daoshipingjia",
            url=daoshipingjia_url,
            credential_env_keys=["DAOSHISPINGJIA_GITHUB_LOGIN", "DAOSHISPINGJIA_GITHUB_PASSWORD"],
            sync_enabled=bool(settings.daoshipingjia_sync_enabled),
            interval_minutes=interval,
        )
        try:
            from app.services import daoshipingjia_sync_service

            source = db.scalar(
                select(KnowledgeSource).where(
                    KnowledgeSource.source_type == "daoshipingjia",
                    KnowledgeSource.url == daoshipingjia_url,
                )
            )
            if source is not None:
                stats = daoshipingjia_sync_service.dataset_preview()
                daoshipingjia_sync_service.apply_dataset_metadata(
                    source, stats, refresh_mode=str((source.config or {}).get("refresh_mode") or "published_snapshot")
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("导师评价网数据源概况初始化失败，已跳过：%s", type(exc).__name__)

    db.commit()

    # 招生名录：迁移本地 camps.json 与旧知识库缓存（幂等，不删除原始数据）
    try:
        admissions_service.seed_local_notices(db)
        admissions_service.sync_camps_to_knowledge_entries(db)
        admissions_service.migrate_legacy_knowledge_entries(db)
    except Exception:  # noqa: BLE001
        logger.warning("招生名录启动迁移失败，已回退本地只读数据")
        db.rollback()

    # 旧公开精选链接按既定规则重分类（幂等，先迁移后不再自动导入）
    try:
        curated_link_service.reclassify_legacy_links(db, apply=True)
    except Exception:  # noqa: BLE001
        logger.warning("旧公开精选链接重分类迁移失败，已保留原数据")
        db.rollback()

    # 私人评价链接种子（默认空清单）；旧公开链接种子文件不再自动导入
    curated_link_service.seed_curated_links(db)
    curated_link_service.sync_missing_seed_curated_links(db)

    # 内置评价（四份附件与站点脱敏快照归一化产物）：按 builtin_key 仅补缺，不覆盖人工编辑/下架
    try:
        curated_link_service.seed_builtin_reviews(db)
    except Exception:  # noqa: BLE001
        logger.warning("内置评价同步失败，已跳过本次内置条目补缺")
        db.rollback()
    # 内置站点个人姓名类评价挂接到统一导师总表（幂等补建允许空字段导师，团队/方向/歧义不挂靠）
    try:
        mentor_review_service.bind_unmatched_person_builtin_reviews(db)
    except Exception:  # noqa: BLE001
        logger.warning("内置评价导师挂接失败，已保留原数据")
        db.rollback()
