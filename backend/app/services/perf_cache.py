"""进程内有界缓存、单飞（singleflight）与 JSON 响应缓存基础设施。

约束：
- 缓存仅保存公开只读响应或全局聚合结果，不保存用户私有数据、凭证或联系方式原文；
- 有界 LRU（条目数 + 字节上限），命中过期自动移除；TTL 同时作为多 worker 跨进程最终一致上界；
- 相同 key 的并发未命中仅一个线程构建，其余等待同一结果，避免缓存击穿；
- 可通过 `PERF_CACHE_ENABLED=false` 关闭，退回直接查询路径（fail-open）。
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from fastapi.responses import Response

from app.core.perf_settings import get_perf_settings

MISS = object()


class BoundedLRUCache:
    """线程安全有界 LRU 缓存：支持条目数与估算字节上限以及可选 TTL。"""

    def __init__(self, max_entries: int = 512, max_bytes: int = 64 * 1024 * 1024) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.Lock()
        self._data: "OrderedDict[Any, tuple[Any, int, float | None]]" = OrderedDict()
        self._bytes = 0

    def get(self, key: Any, *, now: float | None = None) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return MISS
            value, size, expires_at = entry
            if expires_at is not None and (now if now is not None else time.monotonic()) >= expires_at:
                del self._data[key]
                self._bytes -= size
                return MISS
            self._data.move_to_end(key)
            return value

    def set(
        self,
        key: Any,
        value: Any,
        *,
        size: int = 0,
        ttl: float | None = None,
        now: float | None = None,
    ) -> bool:
        size = max(0, int(size))
        if size > self.max_bytes:
            return False
        expires_at = None
        if ttl is not None:
            if ttl <= 0:
                return False
            expires_at = (now if now is not None else time.monotonic()) + ttl
        with self._lock:
            existing = self._data.pop(key, None)
            if existing is not None:
                self._bytes -= existing[1]
            self._data[key] = (value, size, expires_at)
            self._bytes += size
            while self._data and (len(self._data) > self.max_entries or self._bytes > self.max_bytes):
                _oldest_key, (old_value, old_size, _old_exp) = self._data.popitem(last=False)
                self._bytes -= old_size
        return True

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class _Call:
    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class SingleFlight:
    """按 key 合并在途构建：相同 key 仅一个调用执行构建，其余等待并复用结果。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: dict[Any, _Call] = {}

    def run(self, key: Any, fn: Callable[[], Any]) -> Any:
        with self._lock:
            call = self._calls.get(key)
            if call is None:
                call = _Call()
                self._calls[key] = call
                leader = True
            else:
                leader = False
        if leader:
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001 - 透传给等待者
                call.error = exc
                call.event.set()
                with self._lock:
                    if self._calls.get(key) is call:
                        del self._calls[key]
                raise
            call.result = result
            call.event.set()
            with self._lock:
                if self._calls.get(key) is call:
                    del self._calls[key]
            return result
        call.event.wait()
        if call.error is not None:
            raise call.error
        return call.result


_CACHES: dict[str, BoundedLRUCache] = {}
_CACHES_LOCK = threading.Lock()
_SINGLEFLIGHT = SingleFlight()


def get_cache(name: str) -> BoundedLRUCache:
    """按名称获取进程内有界 LRU 缓存（容量参数来自配置，懒初始化）。"""

    cache = _CACHES.get(name)
    if cache is not None:
        return cache
    with _CACHES_LOCK:
        cache = _CACHES.get(name)
        if cache is None:
            settings = get_perf_settings()
            cache = BoundedLRUCache(
                max_entries=max(16, int(settings.perf_cache_max_entries or 512)),
                max_bytes=max(1024 * 1024, int(settings.perf_cache_max_bytes or 64 * 1024 * 1024)),
            )
            _CACHES[name] = cache
    return cache


def get_singleflight() -> SingleFlight:
    return _SINGLEFLIGHT


def cache_enabled() -> bool:
    return bool(get_perf_settings().perf_cache_enabled)


def current_revisions() -> tuple[int, int]:
    """返回当前 `(data_revision, config_revision)`，供缓存键使用。"""

    from app.db.session import get_data_revision
    from app.services.runtime_config_service import get_config_revision

    return get_data_revision(), get_config_revision()


def reset_caches() -> None:
    """清空全部响应缓存（测试或配置切换时使用）。"""

    with _CACHES_LOCK:
        for cache in _CACHES.values():
            cache.clear()


def encode_json_bytes(payload: Any) -> bytes:
    """按 FastAPI JSONResponse 相同参数编码响应体，保证与既有接口字节结构等价。"""

    try:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        from fastapi.encoders import jsonable_encoder

        return json.dumps(
            jsonable_encoder(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")


def cached_json_response(
    cache_name: str,
    key: Any,
    builder: Callable[[], Any],
    *,
    ttl: float | None = None,
) -> Any:
    """带单飞与有界 LRU 的 JSON 响应构建器。

    缓存命中直接返回已编码 JSON 字节的 `Response`；缓存关闭、TTL<=0 或编码失败时 fail-open
    返回 `builder()` 的原始字典，保持既有 FastAPI 序列化路径与错误语义不变。
    """

    settings = get_perf_settings()
    if not settings.perf_cache_enabled:
        return builder()
    effective_ttl = float(settings.public_list_cache_seconds if ttl is None else ttl)
    if effective_ttl <= 0:
        return builder()
    cache = get_cache(cache_name)
    now = time.monotonic()
    hit = cache.get(key, now=now)
    if hit is not MISS:
        return Response(content=hit, media_type="application/json")

    def _build() -> Any:
        payload = builder()
        try:
            body = encode_json_bytes(payload)
        except (TypeError, ValueError):
            return payload
        cache.set(key, body, size=len(body), ttl=effective_ttl)
        return body

    result = _SINGLEFLIGHT.run((cache_name, key), _build)
    if isinstance(result, (bytes, bytearray)):
        return Response(content=bytes(result), media_type="application/json")
    return result
