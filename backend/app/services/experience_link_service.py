"""经验分析（经验链接）运营管理服务：查看、新建、编辑、软下架与同步共存。

数据存储复用 `data/knowledge/experience_links.json`（不新增数据库表），所有读写与同步任务共用
`experience_sync_service.EXPERIENCE_LOCK` 并原子写入；人工维护条目写入 `manual_override` 与展示状态，
同步任务通过 `experience_sync_service.merge_sync_dataset` 保留人工编辑与下架记录。
"""
from __future__ import annotations

import copy
import hashlib
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.errors import AppError
from app.services import experience_sync_service

VALID_DISPLAY_STATUSES = ("visible", "hidden", "offline")
DISPLAY_STATUS_LABELS = {"visible": "展示中", "hidden": "已隐藏", "offline": "已下架"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _target_path() -> Path:
    return experience_sync_service.experience_links_path()


def _normalize_item(raw: dict[str, Any]) -> dict[str, Any]:
    item = dict(raw or {})
    status = str(item.get("display_status") or "visible").strip() or "visible"
    if status not in VALID_DISPLAY_STATUSES:
        status = "visible"
    item["display_status"] = status
    item["display_status_label"] = DISPLAY_STATUS_LABELS.get(status, status)
    item["manual_override"] = bool(item.get("manual_override"))
    if not isinstance(item.get("tags"), list):
        item["tags"] = []
    return item


def _validate_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if not _DATE_RE.match(text):
        raise AppError(422, "invalid_date", "更新日期需为 YYYY-MM-DD 格式")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise AppError(422, "invalid_date", "更新日期需为合法的 YYYY-MM-DD 日期") from exc
    return text


def _validate_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise AppError(422, "validation_error", "请填写链接 URL")
    canonical = experience_sync_service.canonicalize_external_url(raw)
    if not canonical:
        raise AppError(
            422,
            "invalid_url",
            "链接需为有效的 http/https 外部链接，且不能指向保研信息网站内或内网地址",
        )
    return canonical


def _canonical_key(value: Any) -> str:
    url = experience_sync_service.canonicalize_external_url(value)
    return url or str(value or "").strip().lower()


def _validate_tags(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise AppError(422, "validation_error", "tags 需为字符串数组")
    tags = [str(tag).strip() for tag in value if str(tag).strip()]
    return tags[:20]


def _validate_status(value: Any, *, default: str = "visible") -> str:
    if value in (None, ""):
        return default
    status = str(value).strip()
    if status not in VALID_DISPLAY_STATUSES:
        raise AppError(422, "invalid_display_status", "展示状态需为 visible / hidden / offline")
    return status


def _clean_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _load_locked() -> tuple[Path, dict[str, Any]]:
    path = _target_path()
    # 读取缓存返回共享只读对象；写入路径需要修改条目，先深拷贝避免污染并发读者看到的缓存
    dataset = copy.deepcopy(experience_sync_service.read_experience_dataset(path))
    return path, dataset


def _save_locked(path: Path, dataset: dict[str, Any]) -> None:
    dataset = dict(dataset or {})
    dataset["items"] = list(dataset.get("items") or [])
    dataset["updated_at"] = _now_iso()
    experience_sync_service._atomic_write_json(path, dataset)


def list_admin_items(
    *,
    q: str | None = None,
    status: str | None = None,
    display_status: str | None = None,
    tag: str | None = None,
    source: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """分页查询经验链接（含隐藏/下架条目），支持关键词、状态、标签与来源筛选。"""

    with experience_sync_service.EXPERIENCE_LOCK:
        _path, dataset = _load_locked()
    raw_items = [_normalize_item(item) for item in (dataset.get("items") or []) if isinstance(item, dict)]
    query = str(q or "").strip().casefold()
    status_filter = str(status or display_status or "").strip()
    if status_filter in {"all", "全部"}:
        status_filter = ""
    tag_filter = str(tag or "").strip().casefold()
    source_filter = str(source or "").strip().casefold()

    filtered: list[dict[str, Any]] = []
    for item in raw_items:
        if status_filter and item.get("display_status") != status_filter:
            continue
        if tag_filter and not any(tag_filter in str(value).casefold() for value in (item.get("tags") or [])):
            continue
        if source_filter and source_filter not in " ".join(
            [str(item.get("source_name") or ""), str(item.get("source_host") or "")]
        ).casefold():
            continue
        if query:
            haystack = " ".join(
                [
                    str(item.get("title") or ""),
                    str(item.get("summary") or ""),
                    str(item.get("source_name") or ""),
                    str(item.get("source_host") or ""),
                    str(item.get("url") or ""),
                    str(item.get("link_label") or ""),
                    str(item.get("source_note") or ""),
                    str(item.get("confidence_note") or ""),
                    " ".join(str(value) for value in (item.get("tags") or [])),
                ]
            ).casefold()
            if query not in haystack:
                continue
        filtered.append(item)
    filtered.sort(
        key=lambda item: (
            str(item.get("updated_at") or item.get("updated_date") or ""),
            str(item.get("id") or ""),
        ),
        reverse=True,
    )
    counts = {"visible": 0, "hidden": 0, "offline": 0}
    for item in raw_items:
        status_value = str(item.get("display_status") or "visible")
        if status_value in counts:
            counts[status_value] += 1
    total = len(filtered)
    start = (max(1, page) - 1) * page_size
    return {
        "items": filtered[start : start + page_size],
        "total": total,
        "page": max(1, page),
        "page_size": page_size,
        "meta": {
            "total": total,
            "total_items": len(raw_items),
            "visible_count": counts["visible"],
            "hidden_count": counts["hidden"],
            "offline_count": counts["offline"],
            "updated_at": dataset.get("updated_at"),
            "collected_at": dataset.get("collected_at"),
        },
    }


def get_item(item_id: str) -> dict[str, Any]:
    """读取单条经验链接详情，不存在返回 404。"""

    with experience_sync_service.EXPERIENCE_LOCK:
        _path, dataset = _load_locked()
    for raw in dataset.get("items") or []:
        if isinstance(raw, dict) and str(raw.get("id") or "") == str(item_id):
            return _normalize_item(raw)
    raise AppError(404, "experience_link_not_found", "经验链接不存在")


def _build_payload(payload: dict[str, Any], *, existing: dict[str, Any] | None = None, partial: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if "title" in payload or not partial:
        title = str(payload.get("title") or "").strip()
        if not title or len(title) > 250:
            raise AppError(422, "validation_error", "标题不能为空且不超过 250 字符")
        result["title"] = title
    if "url" in payload or not partial:
        result["url"] = _validate_url(payload.get("url"))
    for field, limit in (
        ("summary", 4000),
        ("source_name", 200),
        ("source_url", 1000),
        ("source_note", 1000),
        ("confidence_note", 1000),
        ("link_label", 200),
    ):
        if field in payload:
            result[field] = _clean_text(payload.get(field), limit)
    if "updated_date" in payload:
        result["updated_date"] = _validate_date(payload.get("updated_date"))
    if "tags" in payload:
        result["tags"] = _validate_tags(payload.get("tags"))
    elif not partial:
        result["tags"] = []
    if "display_status" in payload or not partial:
        result["display_status"] = _validate_status(payload.get("display_status"))
    if existing is not None and "display_status" in result and result["display_status"] == "visible":
        result["deleted_at"] = None
    if not partial:
        result.setdefault("summary", None)
        result.setdefault("source_name", None)
        result.setdefault("source_url", None)
        result.setdefault("source_note", None)
        result.setdefault("confidence_note", None)
        result.setdefault("updated_date", None)
        result.setdefault("tags", [])
        result.setdefault("display_status", "visible")
    return result


def create_item(payload: dict[str, Any], *, admin_username: str | None = None) -> dict[str, Any]:
    """新建经验链接并原子写入文件；URL 重复返回 409。"""

    data = _build_payload(payload, partial=False)
    with experience_sync_service.EXPERIENCE_LOCK:
        path, dataset = _load_locked()
        items = [item for item in (dataset.get("items") or []) if isinstance(item, dict)]
        canonical = data["url"]
        for raw in items:
            if _canonical_key(raw.get("url")) == canonical:
                raise AppError(409, "url_exists", "该 URL 已存在于经验链接库中")
        existing_ids = {str(raw.get("id") or "") for raw in items}
        base_id = "exp_" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]
        item_id = base_id
        suffix = 1
        while item_id in existing_ids:
            item_id = f"{base_id}_{suffix}"
            suffix += 1
        now = _now_iso()
        host = (urlparse(canonical).hostname or "").lower()
        source_name = data.get("source_name") or experience_sync_service._source_name_for_host(host)
        item: dict[str, Any] = {
            "id": item_id,
            "title": data["title"],
            "url": canonical,
            "source_name": source_name,
            "source_host": host,
            "summary": data.get("summary"),
            "updated_date": data.get("updated_date"),
            "tags": data.get("tags") or [],
            "source_url": data.get("source_url"),
            "link_label": data.get("link_label"),
            "link_kind": "admin_manual",
            "discovered_via": "运营维护",
            "source_note": data.get("source_note"),
            "confidence_note": data.get("confidence_note"),
            "related_articles": [],
            "related_article_count": 0,
            "display_status": data.get("display_status") or "visible",
            "manual_override": True,
            "created_by": "admin",
            "updated_by": "admin",
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
            "_admin_username": admin_username,
        }
        item.pop("_admin_username", None)
        items.append(item)
        dataset["items"] = items
        _save_locked(path, dataset)
        return _normalize_item(item)


def update_item(item_id: str, payload: dict[str, Any], *, admin_username: str | None = None) -> dict[str, Any]:
    """部分更新经验链接；URL 变更需唯一，编辑后标记 manual_override。"""

    with experience_sync_service.EXPERIENCE_LOCK:
        path, dataset = _load_locked()
        items = [item for item in (dataset.get("items") or []) if isinstance(item, dict)]
        target = next((item for item in items if str(item.get("id") or "") == str(item_id)), None)
        if target is None:
            raise AppError(404, "experience_link_not_found", "经验链接不存在")
        data = _build_payload(payload, existing=target, partial=True)
        if "url" in data:
            canonical = data["url"]
            for raw in items:
                if raw is target:
                    continue
                if _canonical_key(raw.get("url")) == canonical:
                    raise AppError(409, "url_exists", "该 URL 已存在于经验链接库中")
        for field, value in data.items():
            target[field] = value
        if "url" in data:
            target["source_host"] = (urlparse(data["url"]).hostname or "").lower()
            if not target.get("source_name"):
                target["source_name"] = experience_sync_service._source_name_for_host(target["source_host"])
        if "title" in data:
            target["title"] = data["title"]
        target["manual_override"] = True
        target["updated_by"] = "admin"
        target["updated_at"] = _now_iso()
        if not target.get("created_by"):
            target["created_by"] = "admin"
        dataset["items"] = items
        _save_locked(path, dataset)
        return _normalize_item(target)


def offline_item(item_id: str, *, admin_username: str | None = None) -> dict[str, Any]:
    """软下架经验链接（display_status=offline、deleted_at=now、manual_override=True）。"""

    with experience_sync_service.EXPERIENCE_LOCK:
        path, dataset = _load_locked()
        items = [item for item in (dataset.get("items") or []) if isinstance(item, dict)]
        target = next((item for item in items if str(item.get("id") or "") == str(item_id)), None)
        if target is None:
            raise AppError(404, "experience_link_not_found", "经验链接不存在")
        now = _now_iso()
        target["display_status"] = "offline"
        target["deleted_at"] = now
        target["manual_override"] = True
        target["updated_by"] = "admin"
        target["updated_at"] = now
        if not target.get("created_by"):
            target["created_by"] = "admin"
        dataset["items"] = items
        _save_locked(path, dataset)
        return _normalize_item(target)
