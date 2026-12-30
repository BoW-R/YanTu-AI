"""本地知识库加载器：Pydantic 校验、非法条目跳过、不可变快照与节流热重载。

可替换数据源入口：`KNOWLEDGE_DIR` 指向的目录（默认 `data/knowledge/`），
按 `data/knowledge/SCHEMA.md` 替换/追加 policies/universities/camps/mentors JSON 与 manifest.json，
无需修改代码；非法条目会记录到 `invalid_entries` 并在 `/api/knowledge/meta` 暴露原因，不阻塞启动。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.perf_settings import get_perf_settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.knowledge.models import (
    BaseKnowledgeItem,
    CampItem,
    MentorItem,
    PolicyItem,
    UniversityItem,
)
from app.services.credibility import CREDIBILITY_PRIORITY, Credibility, label_for

logger = logging.getLogger("yantu.knowledge.loader")

DATASET_SPECS: dict[str, tuple[type[BaseKnowledgeItem], str, str]] = {
    # 文件名 -> (模型, id 前缀, category)
    "policies.json": (PolicyItem, "pol_", "policy"),
    "universities.json": (UniversityItem, "uni_", "university"),
    "camps.json": (CampItem, "camp_", "camp"),
    "mentors.json": (MentorItem, "men_", "mentor"),
}


class KnowledgeSnapshot:
    """一次完整加载产出的不可变知识快照；并发读者只看到完整旧快照或完整新快照。"""

    __slots__ = (
        "datasets",
        "search_text_index",
        "normalized_index",
        "school_names_sorted",
        "manifest",
        "invalid_entries",
        "loaded",
        "mtimes",
        "version",
        "policies_sorted",
    )

    def __init__(
        self,
        *,
        datasets: dict[str, list[BaseKnowledgeItem]],
        search_text_index: dict[str, str],
        normalized_index: dict[str, dict[str, str]],
        school_names_sorted: list[str],
        manifest: dict[str, Any],
        invalid_entries: list[dict[str, Any]],
        loaded: bool,
        mtimes: dict[str, int],
        version: int,
        policies_sorted: list[PolicyItem],
    ) -> None:
        self.datasets = datasets
        self.search_text_index = search_text_index
        self.normalized_index = normalized_index
        self.school_names_sorted = school_names_sorted
        self.manifest = manifest
        self.invalid_entries = invalid_entries
        self.loaded = loaded
        self.mtimes = mtimes
        self.version = version
        self.policies_sorted = policies_sorted


class KnowledgeLoader:
    """本地知识库加载器：按 `DATASET_SPECS` 读取 JSON，逐条 Pydantic 校验并隔离非法条目，支持按文件 mtime 热重载。"""

    def __init__(self, directory: str | Path) -> None:
        """初始化加载器并立即强制加载一次；维护线程锁、mtime 签名、不可变快照与 manifest。"""

        self.directory = Path(directory)
        self._lock = threading.Lock()
        self._last_check = time.monotonic()
        self._snapshot = KnowledgeSnapshot(
            datasets={"policies": [], "universities": [], "camps": [], "mentors": []},
            search_text_index={},
            normalized_index={},
            school_names_sorted=[],
            manifest={
                "version": "unknown",
                "updated_at": None,
                "snapshot_note": "本地知识快照，不含实时数据。",
                "files": {},
            },
            invalid_entries=[],
            loaded=False,
            mtimes={},
            version=0,
            policies_sorted=[],
        )
        self.load(force=True)

    @property
    def datasets(self) -> dict[str, list[BaseKnowledgeItem]]:
        return self._snapshot.datasets

    @property
    def search_text_index(self) -> dict[str, str]:
        return self._snapshot.search_text_index

    @property
    def normalized_index(self) -> dict[str, dict[str, str]]:
        return self._snapshot.normalized_index

    @property
    def school_names_sorted(self) -> list[str]:
        return self._snapshot.school_names_sorted

    @property
    def manifest(self) -> dict[str, Any]:
        return self._snapshot.manifest

    @property
    def invalid_entries(self) -> list[dict[str, Any]]:
        return self._snapshot.invalid_entries

    @property
    def loaded(self) -> bool:
        return self._snapshot.loaded

    @property
    def snapshot_version(self) -> int:
        """快照版本号：每次成功重载递增，供派生缓存键使用。"""

        return self._snapshot.version

    @property
    def policies_sorted(self) -> list[PolicyItem]:
        """预排序且排除 hidden 的政策列表（与公开列表排序键一致，避免每请求全量排序）。"""

        return self._snapshot.policies_sorted

    def _read_json(self, path: Path) -> Any:
        """读取并解析 UTF-8 JSON 文件；解析错误由调用方捕获并记入 `invalid_entries`。"""

        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def _signature(self) -> dict[str, int]:
        """计算四个数据集文件与 `manifest.json` 的 mtime_ns 签名（单次 stat，不存在记为 -1）。"""

        sig: dict[str, int] = {}
        for name in [*DATASET_SPECS.keys(), "manifest.json"]:
            try:
                sig[name] = (self.directory / name).stat().st_mtime_ns
            except OSError:
                sig[name] = -1
        return sig

    def load(self, force: bool = False) -> None:
        """线程安全加载入口：加锁后执行 `_load_unlocked`，避免并发重载竞争。"""

        with self._lock:
            self._load_unlocked(force=force)
            self._last_check = time.monotonic()

    def ensure_fresh(self) -> None:
        """比对文件 mtime 签名，发现变化时在锁内二次校验并只重载一次（单飞）；供直接调用即时生效。"""

        if self._signature() == self._snapshot.mtimes:
            return
        with self._lock:
            sig = self._signature()
            if sig == self._snapshot.mtimes:
                return
            self._load_unlocked(force=True, signature=sig)
            self._last_check = time.monotonic()

    def _build_indexes(
        self, datasets: dict[str, list[BaseKnowledgeItem]]
    ) -> tuple[dict[str, str], dict[str, dict[str, str]], list[str]]:
        """基于已加载数据集预构建只读检索文本与归一字段索引，与检索器现有计算逐字符一致。"""

        search_text_index: dict[str, str] = {}
        normalized_index: dict[str, dict[str, str]] = {}
        school_names: set[str] = set()

        def _normalize(value: Any) -> str:
            if not value:
                return ""
            import re

            return re.sub(r"[\s·\-_（）()]", "", str(value)).lower()

        for items in datasets.values():
            for item in items:
                parts = [item.title, item.confidence_note, " ".join(item.tags)]
                data = item.model_dump()
                for key in (
                    "summary", "document_title", "school", "college", "major", "requirements_text",
                    "name", "lab", "title", "region", "research_interests", "research_directions",
                    "majors", "clauses", "colleges", "tier_tags",
                ):
                    value = data.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                    elif isinstance(value, list):
                        parts.append(" ".join(str(v) for v in value if isinstance(v, (str, int))))
                    elif isinstance(value, dict):
                        parts.append(" ".join(str(v) for v in value.values() if isinstance(v, str)))
                search_text_index[item.id] = " ".join(parts)
                normalized_index[item.id] = {
                    "school": _normalize(getattr(item, "school", None)),
                    "college": _normalize(getattr(item, "college", None)),
                    "region": _normalize(getattr(item, "region", None)),
                    "research_interests": _normalize(
                        " ".join(str(x) for x in (getattr(item, "research_interests", None) or []))
                    ),
                }
                school = getattr(item, "school", None)
                if school and isinstance(school, str):
                    school_names.add(school)

        return search_text_index, normalized_index, sorted(school_names, key=len, reverse=True)

    def _build_policies_sorted(self, datasets: dict[str, list[BaseKnowledgeItem]]) -> list[PolicyItem]:
        """预排序政策条目：按可信度优先级与适用年份倒序，稳定保留原始数据顺序。"""

        visible: list[PolicyItem] = []
        for item in datasets.get("policies") or []:
            if not isinstance(item, PolicyItem):
                continue
            if (item.model_extra or {}).get("hidden"):
                continue
            visible.append(item)
        visible.sort(key=lambda item: (CREDIBILITY_PRIORITY.get(item.credibility, 99), -(item.applicable_year or 0)))
        return visible

    def _load_unlocked(self, force: bool = False, signature: dict[str, int] | None = None) -> None:
        """实际加载与校验逻辑：读取 manifest 与各数据集，校验 id 前缀/重复、Pydantic 字段、

        `applicable_year` 为空时的可信度限制、`scope=college` 必须填写 college；
        非法条目记录原因并跳过，文件缺失保持空集且不报错。加载失败时保留上一份可用快照。
        """

        sig = signature if signature is not None else self._signature()
        # 未强制且文件 mtime 未变化时直接复用已加载数据（热重载缓存命中）
        if not force and sig == self._snapshot.mtimes and self._snapshot.loaded:
            return
        try:
            snapshot = self._build_snapshot(sig)
        except Exception as exc:  # noqa: BLE001 - 保留上一份可用快照，避免线上数据被清空
            logger.error("知识库重载失败，已保留上一份可用快照：%s", type(exc).__name__)
            return
        self._snapshot = snapshot

    def _build_snapshot(self, sig: dict[str, int]) -> KnowledgeSnapshot:
        datasets: dict[str, list[BaseKnowledgeItem]] = {
            "policies": [], "universities": [], "camps": [], "mentors": []
        }
        invalid: list[dict[str, Any]] = []
        manifest: dict[str, Any] = {
            "version": "unknown",
            "updated_at": None,
            "snapshot_note": "本地知识快照，不含实时数据。",
            "files": {},
        }

        manifest_path = self.directory / "manifest.json"
        if manifest_path.exists():
            try:
                raw = self._read_json(manifest_path)
                if isinstance(raw, dict):
                    manifest.update(raw)
            except (json.JSONDecodeError, OSError) as exc:
                invalid.append({"file": "manifest.json", "id": None, "reason": f"manifest 解析失败: {exc}"})

        for filename, (model_cls, prefix, _category) in DATASET_SPECS.items():
            path = self.directory / filename
            key = filename.replace(".json", "")
            if not path.exists():
                continue
            try:
                raw = self._read_json(path)
            except (json.JSONDecodeError, OSError) as exc:
                invalid.append({"file": filename, "id": None, "reason": f"JSON 解析失败: {exc}"})
                continue

            items_raw = raw.get("items") if isinstance(raw, dict) else raw
            if not isinstance(items_raw, list):
                invalid.append({"file": filename, "id": None, "reason": "缺少 items 数组"})
                continue

            seen_ids: set[str] = set()
            for index, entry in enumerate(items_raw):
                entry_id = entry.get("id") if isinstance(entry, dict) else None
                try:
                    if not isinstance(entry, dict):
                        raise ValueError("条目必须为对象")
                    if isinstance(entry_id, str) and not entry_id.startswith(prefix):
                        raise ValueError(f"id 必须以 {prefix} 开头")
                    if isinstance(entry_id, str) and entry_id in seen_ids:
                        raise ValueError("id 在本数据集内重复")
                    model = model_cls.model_validate(entry)
                    # 数据来源与年份校验：适用年份为空时必须标注历史参考或待核验，禁止冒充官方已核验
                    if model.applicable_year is None and model.credibility not in {
                        Credibility.HISTORICAL_REFERENCE.value,
                        Credibility.PENDING_VERIFICATION.value,
                    }:
                        raise ValueError("applicable_year 为空时必须标注历史参考或待核验")
                    if isinstance(model, PolicyItem) and model.scope == "college" and not model.college:
                        raise ValueError("scope=college 时必须填写 college")
                    seen_ids.add(model.id)
                    datasets[key].append(model)
                except (ValidationError, ValueError) as exc:
                    reason = str(exc)
                    if isinstance(exc, ValidationError):
                        reason = "; ".join(
                            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
                        )
                    invalid.append({"file": filename, "id": entry_id, "index": index, "reason": reason})

        search_text_index, normalized_index, school_names_sorted = self._build_indexes(datasets)
        policies_sorted = self._build_policies_sorted(datasets)
        previous = self._snapshot
        return KnowledgeSnapshot(
            datasets=datasets,
            search_text_index=search_text_index,
            normalized_index=normalized_index,
            school_names_sorted=school_names_sorted,
            manifest=manifest,
            invalid_entries=invalid,
            loaded=True,
            mtimes=sig,
            version=(previous.version if previous is not None else 0) + 1,
            policies_sorted=policies_sorted,
        )

    def counts(self) -> dict[str, int]:
        """返回四个数据集当前有效条目计数（policies/universities/camps/mentors）。"""

        snapshot = self._snapshot
        return {key: len(value) for key, value in snapshot.datasets.items()}

    def snapshot_at(self) -> str | None:
        """返回 manifest 中的 `updated_at` 快照时间，缺失时返回 None。"""

        value = self._snapshot.manifest.get("updated_at")
        return str(value) if value is not None else None

    def wrap(
        self,
        item: BaseKnowledgeItem,
        category: str,
        *,
        current_year: int | None = None,
        force_historical: bool = False,
    ) -> dict[str, Any]:
        """统一 API 包装：保留溯源字段与中文可信度标记。"""
        credibility = item.credibility
        label = label_for(credibility)
        note = item.confidence_note

        if current_year is None:
            current_year = get_settings().resolved_current_year

        # 数据来源与年份校验：非当年夏令营/预推免通知强制降级为历史参考并附加年份提示（不改变原数据文件）
        if category == "camp" and item.applicable_year is not None and item.applicable_year != current_year:
            if credibility == Credibility.OFFICIAL_VERIFIED.value or force_historical:
                credibility = Credibility.HISTORICAL_REFERENCE.value
            label = label_for(credibility)
            if "历史参考" not in label:
                label = f"{label}（非当年，历史参考）"
            note = f"{note}（适用年份 {item.applicable_year}，非当前年份）"

        source = item.source.model_dump()
        data = item.model_dump()
        return {
            "id": item.id,
            "title": item.title,
            "category": category,
            "applicable_year": item.applicable_year,
            "credibility": credibility,
            "credibility_label": label,
            "credibility_note": note,
            "source": source,
            "tags": list(item.tags),
            "updated_at": item.updated_at,
            "data": data,
        }


_LOADERS: dict[str, KnowledgeLoader] = {}
_LOADERS_LOCK = threading.Lock()


def get_loader() -> KnowledgeLoader:
    """按 `KNOWLEDGE_DIR` 绝对路径获取或创建加载器单例；已存在时按检查节流调用热重载检查。

    这也是替换知识数据源的统一入口；`KNOWLEDGE_CHECK_TTL_SECONDS` 控制每请求 5 次 stat 的检查间隔，
    期间读路径直接使用当前不可变快照，避免高频请求重复文件系统调用。
    """

    settings = get_settings()
    directory = str(Path(settings.knowledge_dir).resolve())
    loader = _LOADERS.get(directory)
    if loader is not None:
        ttl = float(get_perf_settings().knowledge_check_ttl_seconds or 0.0)
        if ttl <= 0:
            loader.ensure_fresh()
        else:
            now = time.monotonic()
            if now - loader._last_check >= ttl:
                loader._last_check = now
                loader.ensure_fresh()
        return loader
    with _LOADERS_LOCK:
        loader = _LOADERS.get(directory)
        if loader is None:
            loader = KnowledgeLoader(directory)
            _LOADERS[directory] = loader
        else:
            loader.ensure_fresh()
        return loader


def reset_loaders() -> None:
    """清空加载器缓存（线程安全），供测试或切换 `KNOWLEDGE_DIR` 后重新加载。"""

    with _LOADERS_LOCK:
        _LOADERS.clear()
