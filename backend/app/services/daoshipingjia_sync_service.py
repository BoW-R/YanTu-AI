"""导师评价网（daoshipingjia.net）数据源的刷新与进度编排。

设计边界：
- 一键更新优先使用服务器进程环境变量中临时注入的采集凭证执行在线采集（不落库、不写日志、不回显）；
- 未配置运行时凭证、Playwright 不可用或采集失败时，自动回退到仓库内已发布的脱敏快照，仍可重建知识库；
- 所有写库操作复用 ``seed_builtin_reviews`` 与导师挂接服务，保留运营人工维护和已下架记录；
- 运行过程保存在进程内存中供运营控制台轮询，最终结果与计数写入 ``sync_records``。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.core.errors import AppError
from app.db.models import KnowledgeSource, SyncRecord, utcnow
from app.services import curated_link_service, mentor_review_service
from app.services.credential_service import redact_sensitive
from app.services.runtime_config_service import get_effective_settings as get_settings

logger = logging.getLogger("yantu.daoshipingjia_sync")

SOURCE_TYPE = "daoshipingjia"
SOURCE_NAME = "导师评价网"
SOURCE_URL = "https://daoshipingjia.net/teacher"
SITE_SOURCE_NAME = "daoshipingjia.net 站点采集"
ENV_LOGIN_KEYS = ("DAOSHISPINGJIA_GITHUB_LOGIN", "DAOSHISPINGJIA_GITHUB_PASSWORD")

ProgressCallback = Callable[[str, str, str | None], None]

STEPS: list[tuple[str, str]] = [
    ("prepare", "准备数据源与运行环境"),
    ("online_crawl", "在线采集最新公开评价"),
    ("read_dataset", "读取已发布评价数据集"),
    ("import_reviews", "写入导师评价知识库（保留人工维护）"),
    ("bind_mentors", "挂接统一导师目录"),
    ("finish", "汇总同步结果"),
]
_STEP_WEIGHTS = {
    "prepare": 8,
    "online_crawl": 45,
    "read_dataset": 12,
    "import_reviews": 20,
    "bind_mentors": 10,
    "finish": 5,
}
_TERMINAL = {"success", "failed", "cancelled", "skipped"}
_JOBS_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE_BY_SOURCE: dict[str, str] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _project_roots() -> list[Path]:
    """返回可能的仓库根目录（兼容本地 backend/app 与容器 /app/app 布局）。"""

    file_path = Path(__file__).resolve()
    candidates = [Path.cwd(), Path.cwd().parent]
    candidates.extend(file_path.parents[:4])
    roots: list[Path] = []
    for item in candidates:
        if item not in roots and (item / "data" / "knowledge").exists():
            roots.append(item)
    if not roots:
        roots = [Path.cwd()]
    return roots


def _resolve_review_paths() -> tuple[Path, Path, Path]:
    """定位评价条目文件、manifest 与 daoshipingjia 脱敏快照目录。"""

    settings = get_settings()
    roots = _project_roots()
    entries_value = str(getattr(settings, "review_entries_file", "") or "./data/knowledge/reviews/review_entries.json")
    entries_path = Path(entries_value).expanduser()
    if not entries_path.is_absolute():
        candidates = [Path.cwd() / entries_path, *[root / entries_path for root in roots]]
        resolved = next((candidate for candidate in candidates if candidate.is_file()), None)
        if resolved is not None:
            entries_path = resolved
        else:
            knowledge_value = str(getattr(settings, "knowledge_dir", "") or "./data/knowledge")
            entries_path = Path(knowledge_value).expanduser() / "reviews" / "review_entries.json"
            if not entries_path.is_absolute():
                entries_path = Path.cwd() / entries_path
    reviews_dir = entries_path.parent
    manifest_path = reviews_dir / "review_manifest.json"
    configured_snapshot = str(getattr(settings, "daoshipingjia_snapshot_dir", "") or "").strip()
    snapshot_candidates: list[Path] = []
    if configured_snapshot:
        snapshot_candidates.append(Path(configured_snapshot).expanduser())
    snapshot_candidates.append(reviews_dir / "daoshipingjia")
    knowledge_value = str(getattr(settings, "knowledge_dir", "") or "./data/knowledge")
    knowledge_path = Path(knowledge_value).expanduser()
    if not knowledge_path.is_absolute():
        knowledge_path = Path.cwd() / knowledge_path
    snapshot_candidates.append(knowledge_path / "reviews" / "daoshipingjia")
    snapshot_dir = next((item for item in snapshot_candidates if item.is_dir()), snapshot_candidates[0])
    return entries_path, manifest_path, snapshot_dir


def _find_script(filename: str) -> Path | None:
    roots = _project_roots()
    for root in roots:
        candidate = root / "scripts" / filename
        if candidate.is_file():
            return candidate
    # local repo when running tests from backend/ or repo root
    candidate = Path(__file__).resolve().parents[3] / "scripts" / filename
    if candidate.is_file():
        return candidate
    return None


def _read_manifest(manifest_path: Path) -> dict[str, Any]:
    try:
        if manifest_path.is_file():
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        logger.warning("导师评价网 manifest 读取失败：%s", manifest_path)
    return {}


def _build_dataset_metadata(items: list[dict[str, Any]], manifest: dict[str, Any]) -> dict[str, Any]:
    site_info = manifest.get("site_collection") if isinstance(manifest.get("site_collection"), dict) else {}
    coverage = site_info.get("coverage") if isinstance(site_info.get("coverage"), dict) else {}
    teacher_reviews = [item for item in items if item.get("entry_kind") == "teacher_review"]
    site_reviews = [item for item in teacher_reviews if item.get("source_name") == SITE_SOURCE_NAME]
    return {
        "planned_count": len(items),
        "item_count": len(site_reviews),
        "teacher_review_count": len(teacher_reviews),
        "department_com_count": sum(1 for item in items if item.get("entry_kind") == "department_com"),
        "site_review_count": len(site_reviews),
        "schools_covered": int(coverage.get("schools_covered") or coverage.get("schools") or 0),
        "colleges_covered": int(coverage.get("colleges_covered") or coverage.get("colleges") or 0),
        "teachers_covered": int(
            coverage.get("teachers_covered") or coverage.get("teachers") or len({(i.get("school"), i.get("teacher")) for i in site_reviews if i.get("teacher")})
        ),
        "gaps_count": int(site_info.get("gaps_count") or manifest.get("failed_count") or 0),
        "collected_at": site_info.get("collected_at") or manifest.get("generated_at"),
        "updated_at": manifest.get("generated_at") or site_info.get("collected_at"),
        "partial": bool(site_info.get("partial")),
        "snapshot_index_sha256": site_info.get("snapshot_index_sha256"),
        "dataset_version": manifest.get("schema_version"),
    }


def dataset_preview() -> dict[str, Any]:
    """只读读取已发布数据集统计（供数据源配置页/测试使用）。"""

    entries_path, manifest_path, snapshot_dir = _resolve_review_paths()
    data = curated_link_service.load_review_entries(str(entries_path)) if entries_path.is_file() else {"items": []}
    items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
    manifest = _read_manifest(manifest_path)
    metadata = _build_dataset_metadata(items, manifest)
    return metadata


def apply_dataset_metadata(source: KnowledgeSource, metadata: dict[str, Any], *, refresh_mode: str, job_id: str | None = None) -> None:
    """将非敏感数据集统计写入数据源 config，便于控制台直接展示。"""

    config = dict(source.config or {})
    config["dataset_stats"] = dict(metadata)
    config["refresh_mode"] = refresh_mode
    config["last_refresh_at"] = _now_iso()
    if job_id:
        config["last_refresh_job_id"] = job_id
    source.config = config


def _runtime_creds_present() -> bool:
    return bool(os.environ.get(ENV_LOGIN_KEYS[0], "").strip()) and bool(os.environ.get(ENV_LOGIN_KEYS[1], ""))


def _playwright_available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("playwright") is not None
    except Exception:  # noqa: BLE001
        return False


def _online_crawl_ready() -> tuple[bool, str]:
    script = _find_script("crawl_daoshipingjia.py")
    if script is None:
        return False, "当前运行环境未挂载采集脚本（scripts/crawl_daoshipingjia.py），使用已发布脱敏快照"
    if not _runtime_creds_present():
        return False, "未配置运行时采集凭证（DAOSHISPINGJIA_GITHUB_LOGIN / DAOSHISPINGJIA_GITHUB_PASSWORD），使用已发布脱敏快照；控制台不保存账号信息"
    if not _playwright_available():
        return False, "当前运行环境未安装 Playwright，使用已发布脱敏快照；如需联网采集请在采集环境运行后再一键更新"
    return True, "检测到运行时采集凭证与 Playwright，尝试增量联网采集"


def _run_online_crawl(script: Path, progress: ProgressCallback | None) -> tuple[bool, str]:
    """执行现有采集脚本（凭据仅由子进程环境读取，脚本自身会立即从 environ 移除）。"""

    env = dict(os.environ)
    env.setdefault("DAOSHISPINGJIA_SNAPSHOT_DIR", str(_resolve_review_paths()[2]))
    cmd = [
        sys.executable,
        str(script),
        "--crawl",
        "--all",
        "--resume",
        "--allow-partial",
        "--login-mode",
        "env",
        "--json",
    ]
    if progress:
        progress("online_crawl", "running", "正在联网采集最新公开评价（单站点限速，可能耗时较长）")
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(script.parents[1]),
            env=env,
            capture_output=True,
            text=True,
            timeout=6 * 60 * 60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "联网采集超时，已保留原有快照并降级为已发布快照更新"
    except OSError as exc:
        logger.warning("导师评价网联网采集启动失败：%s", type(exc).__name__)
        return False, "联网采集进程无法启动，已降级为已发布快照更新"
    tail = (completed.stdout or "")[-400:].strip()
    if completed.returncode != 0:
        reason = tail or f"采集脚本退出码 {completed.returncode}"
        safe = redact_sensitive(reason) or "采集失败"
        return False, f"联网采集未完成（{safe}），已保留旧快照并降级为已发布快照更新"
    builder = _find_script("build_review_entries.py")
    if builder is None:
        return False, "联网快照已更新，但当前环境缺少评价构建脚本，已保留并刷新既有发布数据集"
    if progress:
        progress("online_crawl", "running", "联网采集完成，正在重新生成统一评价数据集")
    try:
        built = subprocess.run(
            [sys.executable, str(builder)],
            cwd=str(builder.parents[1]),
            env=env,
            capture_output=True,
            text=True,
            timeout=30 * 60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "评价数据集重建超时，已保留原有发布数据集并继续刷新"
    except OSError:
        return False, "评价数据集重建进程无法启动，已保留原有发布数据集并继续刷新"
    if built.returncode != 0:
        built_tail = (built.stderr or built.stdout or "")[-300:].strip()
        safe = redact_sensitive(built_tail) or "重建失败"
        return False, f"评价数据集重建失败（{safe}），已保留原有发布数据集并继续刷新"
    return True, "联网采集与评价数据集重建完成"


def refresh_dataset(
    db,
    source: KnowledgeSource,
    progress_callback: ProgressCallback | None = None,
    *,
    allow_online: bool = True,
) -> dict[str, Any]:
    """刷新导师评价网数据源并写入评价知识库，返回同步计数。

    该函数不直接创建 SyncRecord；调用方 ``sync_service.sync_source`` 负责统一记录与错误处理。
    """

    def emit(key: str, status: str, detail: str | None = None) -> None:
        if progress_callback:
            progress_callback(key, status, detail)

    emit("prepare", "running", "检查数据源、运行时凭证与采集环境")
    settings = get_settings()
    entries_path, manifest_path, snapshot_dir = _resolve_review_paths()
    live_ready, live_note = _online_crawl_ready() if allow_online else (False, "本次按请求仅使用已发布脱敏快照更新")
    refresh_mode = "published_snapshot"
    online_detail = live_note
    online_warning = ""
    if live_ready:
        script = _find_script("crawl_daoshipingjia.py")
        if script is not None:
            ok, online_detail = _run_online_crawl(script, progress_callback)
            if ok:
                refresh_mode = "online_crawl+published_snapshot"
            else:
                online_warning = online_detail
                emit("online_crawl", "skipped", online_detail)
    else:
        online_warning = online_detail
        emit("online_crawl", "skipped", online_detail)
    emit("prepare", "success", "运行环境检查完成")

    emit("read_dataset", "running", f"读取已发布评价数据集：{entries_path.name}")
    if not entries_path.is_file():
        emit("read_dataset", "failed", "评价数据集文件不存在")
        raise AppError(
            503,
            "daoshipingjia_dataset_missing",
            "导师评价网评价数据集尚未发布，无法刷新；请先部署 data/knowledge/reviews/review_entries.json",
        )
    data = curated_link_service.load_review_entries(str(entries_path))
    items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
    manifest = _read_manifest(manifest_path)
    metadata = _build_dataset_metadata(items, manifest)
    site_reviews = [item for item in items if item.get("source_name") == SITE_SOURCE_NAME and item.get("entry_kind") == "teacher_review"]
    if not site_reviews:
        emit("read_dataset", "failed", "数据集中没有 daoshipingjia.net 站点评价")
        raise AppError(503, "daoshipingjia_dataset_empty", "导师评价网站点数据集为空，已保留现有知识库数据")
    emit("read_dataset", "success", f"读取 {len(items)} 条评价，其中站点评价 {len(site_reviews)} 条")

    emit("import_reviews", "running", "按内置键幂等写入；人工编辑、隐藏或下架记录不覆盖")
    seed_result = curated_link_service.seed_builtin_reviews(db)
    emit(
        "import_reviews",
        "success",
        f"新增 {seed_result.get('inserted', 0)} 条、更新 {seed_result.get('updated', 0)} 条、保留未变/人工记录 {seed_result.get('skipped', 0)} 条",
    )

    emit("bind_mentors", "running", "为站点评价匹配统一导师目录")
    bind_stats = mentor_review_service.bind_unmatched_person_builtin_reviews(db, apply=True)
    emit(
        "bind_mentors",
        "success",
        f"扫描 {bind_stats.get('scanned', 0)} 条，本次关联/补建导师 {bind_stats.get('linked_reviews', 0)} 条",
    )

    db.commit()
    apply_dataset_metadata(source, metadata, refresh_mode=refresh_mode)
    emit(
        "finish",
        "success",
        f"已完成：评价 {metadata.get('planned_count', len(items))} 条，站点评价 {metadata.get('site_review_count', len(site_reviews))} 条，覆盖学校 {metadata.get('schools_covered', 0)} 所",
    )
    return {
        "items": [],  # 由专门服务直接写 CuratedLink，不写入 KnowledgeEntry 缓存表
        "counts": {
            "created": int(seed_result.get("inserted", 0)),
            "updated": int(seed_result.get("updated", 0)),
            "unchanged": int(seed_result.get("skipped", 0)),
            "offline": 0,
            "failed": int(seed_result.get("failed", 0)),
        },
        "dataset": metadata,
        "refresh_mode": refresh_mode,
        "warnings": [online_warning] if online_warning else [],
        "bind": bind_stats,
        "seed": seed_result,
        "credentials_configured": bool(settings.daoshipingjia_configured),
    }


# ---------------------------------------------------------------------------
# 后台任务与进度轮询
# ---------------------------------------------------------------------------


def _new_job(source: KnowledgeSource, admin_id: str | None, admin_username: str | None) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    steps = [
        {
            "key": key,
            "label": label,
            "status": "pending",
            "detail": None,
            "started_at": None,
            "finished_at": None,
        }
        for key, label in STEPS
    ]
    return {
        "job_id": job_id,
        "source_id": source.id,
        "source_name": source.name,
        "status": "running",
        "progress_percent": 0,
        "current_stage": "prepare",
        "current_stage_label": STEPS[0][1],
        "current_stage_detail": None,
        "steps": steps,
        "counts": {},
        "dataset": {},
        "error_code": None,
        "error_message": None,
        "summary": "同步已排队",
        "refresh_mode": None,
        "started_at": _now_iso(),
        "finished_at": None,
        "record_id": None,
        "_admin_id": admin_id,
        "_admin_username": admin_username,
    }


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy({key: value for key, value in job.items() if not key.startswith("_")})


def _progress(job_id: str, key: str, status: str, detail: str | None = None) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        step = next((item for item in job["steps"] if item["key"] == key), None)
        if step is not None:
            step["status"] = status
            if detail is not None:
                step["detail"] = detail
            if status == "running" and not step.get("started_at"):
                step["started_at"] = _now_iso()
            if status in _TERMINAL:
                step["finished_at"] = _now_iso()
        job["current_stage"] = key
        job["current_stage_label"] = next((label for item_key, label in STEPS if item_key == key), key)
        job["current_stage_detail"] = detail
        completed = 0
        current_weight = 0
        for item in job["steps"]:
            weight = _STEP_WEIGHTS.get(item["key"], 5)
            if item["status"] == "success":
                completed += weight
            elif item["status"] in {"skipped", "failed"}:
                completed += weight
            elif item["status"] == "running":
                current_weight = weight
                break
        job["progress_percent"] = min(95, completed + (min(4, current_weight // 3) if current_weight else 0))


def _start_lock(source_id: str, job_id: str) -> bool:
    with _JOBS_LOCK:
        if source_id in _ACTIVE_BY_SOURCE:
            return False
        _ACTIVE_BY_SOURCE[source_id] = job_id
        return True


def _release_lock(source_id: str, job_id: str) -> None:
    with _JOBS_LOCK:
        if _ACTIVE_BY_SOURCE.get(source_id) == job_id:
            _ACTIVE_BY_SOURCE.pop(source_id, None)


def _prune_jobs() -> None:
    completed = [job for job in _JOBS.values() if job.get("status") in _TERMINAL]
    if len(completed) <= 40:
        return
    completed.sort(key=lambda item: item.get("finished_at") or "")
    for job in completed[: len(completed) - 40]:
        _JOBS.pop(job["job_id"], None)


def start_refresh(
    source: KnowledgeSource,
    *,
    admin_id: str | None = None,
    admin_username: str | None = None,
    background_tasks: Any | None = None,
) -> dict[str, Any]:
    """启动后台刷新任务，立即返回任务快照。"""

    if source.source_type != SOURCE_TYPE:
        raise AppError(400, "source_type_not_supported", "该接口仅支持导师评价网数据源")
    if not source.enabled:
        raise AppError(400, "source_disabled", "数据源已停用，请先在控制台启用")
    job = _new_job(source, admin_id, admin_username)
    if not _start_lock(source.id, job["job_id"]):
        raise AppError(409, "sync_in_progress", "该数据源正在同步中，请等待当前任务结束")
    with _JOBS_LOCK:
        _JOBS[job["job_id"]] = job
        _prune_jobs()
    if background_tasks is not None:
        background_tasks.add_task(_run_job, job["job_id"], source.id, admin_id, admin_username)
    else:
        thread = threading.Thread(
            target=_run_job,
            args=(job["job_id"], source.id, admin_id, admin_username),
            daemon=True,
            name=f"daoshipingjia-sync-{job['job_id'][:8]}",
        )
        thread.start()
    return _public_job(job)


def _run_job(job_id: str, source_id: str, admin_id: str | None, admin_username: str | None) -> None:
    from app.db.session import get_session_factory
    from app.services import audit_service, sync_service

    session = None
    try:
        session = get_session_factory()()
        record = sync_service.sync_source(
            session,
            source_id,
            trigger_type="manual",
            operator_admin_id=admin_id,
            progress_callback=lambda key, status, detail=None: _progress(job_id, key, status, detail),
        )
        source = session.get(KnowledgeSource, source_id)
        config = dict(getattr(source, "config", None) or {}) if source is not None else {}
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = record.status
                job["record_id"] = record.id
                job["finished_at"] = record.finished_at.isoformat() if record.finished_at else _now_iso()
                job["summary"] = record.summary
                job["error_code"] = record.error_code
                job["error_message"] = record.error_message
                job["refresh_mode"] = config.get("refresh_mode")
                job["dataset"] = dict(config.get("dataset_stats") or {})
                job["counts"] = {
                    "items_fetched": record.items_fetched,
                    "items_created": record.items_created,
                    "items_updated": record.items_updated,
                    "items_unchanged": record.items_unchanged,
                    "items_skipped": record.items_skipped,
                }
                job["progress_percent"] = 100
                if record.status == "failed" and record.error_code:
                    job["current_stage_label"] = "同步失败"
                    for step in job["steps"]:
                        if step["status"] == "running":
                            step["status"] = "failed"
                            step["finished_at"] = job["finished_at"]
                            if record.error_message:
                                step["detail"] = record.error_message
                            break
                elif record.status == "success":
                    for step in job["steps"]:
                        if step["status"] == "pending":
                            step["status"] = "skipped"
                    job["current_stage"] = "finish"
                    job["current_stage_label"] = "更新完成"
                    job["steps"][-1]["status"] = "success"
                    job["steps"][-1]["finished_at"] = job["finished_at"]
        try:
            audit_service.write_audit(
                session,
                audit_service.ACTION_SOURCE_SYNC,
                actor_type="admin",
                actor_id=admin_id,
                actor_username=admin_username,
                target_type="knowledge_source",
                target_id=source_id,
                detail={
                    "job_id": job_id,
                    "record_id": record.id,
                    "status": record.status,
                    "summary": record.summary,
                    "error_code": record.error_code,
                    "refresh_mode": config.get("refresh_mode"),
                },
            )
            session.commit()
        except Exception:  # noqa: BLE001
            session.rollback()
            logger.warning("导师评价网同步审计写入失败：job=%s", job_id)
    except Exception as exc:  # noqa: BLE001
        message = redact_sensitive(str(exc)) or "后台同步异常"
        logger.warning("导师评价网后台同步异常：%s", redact_sensitive(f"{type(exc).__name__}: {exc}"))
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = "failed"
                job["finished_at"] = _now_iso()
                job["error_code"] = "background_sync_failed"
                job["error_message"] = message
                job["summary"] = f"同步失败：{message}"
                job["progress_percent"] = 100
                job["current_stage_label"] = "同步失败"
                for step in job["steps"]:
                    if step["status"] == "running":
                        step["status"] = "failed"
                        step["finished_at"] = job["finished_at"]
                        step["detail"] = message
                        break
    finally:
        if session is not None:
            session.close()
        _release_lock(source_id, job_id)


def get_job(job_id: str, source_id: str | None = None) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return None
        if source_id and job.get("source_id") != source_id:
            return None
        return _public_job(job)


def latest_job(source_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        jobs = [job for job in _JOBS.values() if job.get("source_id") == source_id]
        if not jobs:
            return None
        jobs.sort(key=lambda item: item.get("started_at") or "", reverse=True)
        return _public_job(jobs[0])


def _record_to_job(record: SyncRecord) -> dict[str, Any]:
    status = record.status or "failed"
    return {
        "job_id": record.id,
        "record_id": record.id,
        "source_id": record.source_id,
        "status": status,
        "progress_percent": 100 if status in _TERMINAL else 0,
        "current_stage": "finish" if status in {"success", "skipped"} else "failed",
        "current_stage_label": "更新完成" if status in {"success", "skipped"} else "同步失败",
        "current_stage_detail": record.summary,
        "steps": [],
        "counts": {
            "items_fetched": record.items_fetched,
            "items_created": record.items_created,
            "items_updated": record.items_updated,
            "items_unchanged": record.items_unchanged,
            "items_skipped": record.items_skipped,
        },
        "dataset": {},
        "error_code": record.error_code,
        "error_message": record.error_message,
        "summary": record.summary,
        "refresh_mode": None,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "finished_at": record.finished_at.isoformat() if record.finished_at else None,
    }


def latest_job_with_fallback(db, source_id: str) -> dict[str, Any] | None:
    """优先返回内存中的当前任务；进程重启后回退到最近一条持久化同步记录。"""

    job = latest_job(source_id)
    if job is not None:
        return job
    from sqlalchemy import select

    row = db.scalar(
        select(SyncRecord).where(SyncRecord.source_id == source_id).order_by(SyncRecord.started_at.desc())
    )
    return _record_to_job(row) if row is not None else None