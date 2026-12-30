"""后端性能与并发保护开关配置（从环境变量读取，全部提供向后兼容默认值）。

字段：
- `PERF_CACHE_ENABLED`（默认 true）：响应/文件/映射缓存总开关；
- `PUBLIC_LIST_CACHE_SECONDS`（默认 5）：公开只读列表响应缓存 TTL；
- `MONITOR_SUMMARY_CACHE_SECONDS`（默认 5）：监控概览/趋势缓存 TTL；
- `KNOWLEDGE_CHECK_TTL_SECONDS`（默认 1.0）：`get_loader` 热重载 mtime 检查节流间隔；
- `QUERY_PUSHDOWN_ENABLED`（默认 true）：SQL 过滤/计数/分页下推与影子列开关；
- `SQLITE_BUSY_TIMEOUT_MS`（默认 5000）、`DB_POOL_SIZE`（10）、`DB_MAX_OVERFLOW`（20）、
  `DB_POOL_TIMEOUT_SECONDS`（30）：SQLite 写锁等待与文件库连接池参数；
- `PERF_CACHE_MAX_ENTRIES`（512）、`PERF_CACHE_MAX_BYTES`（67108864）：有界 LRU 容量；
- `RATE_LIMIT_ENABLED`（true）、`RATE_LIMIT_REQUESTS_PER_MINUTE`（12000）、
  `RATE_LIMIT_BURST`（1000）、`RATE_LIMIT_MAX_INFLIGHT`（128）：公开高成本只读接口限流与并发闸门。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.environ.get(name)
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.environ.get(name)
    try:
        value = float(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


@dataclass(frozen=True)
class PerfSettings:
    perf_cache_enabled: bool = True
    public_list_cache_seconds: float = 5.0
    monitor_summary_cache_seconds: float = 5.0
    knowledge_check_ttl_seconds: float = 1.0
    query_pushdown_enabled: bool = True
    sqlite_busy_timeout_ms: int = 5000
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_seconds: float = 30.0
    perf_cache_max_entries: int = 512
    perf_cache_max_bytes: int = 64 * 1024 * 1024
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = 12000
    rate_limit_burst: int = 1000
    rate_limit_max_inflight: int = 128


@lru_cache(maxsize=1)
def get_perf_settings() -> PerfSettings:
    """读取并缓存性能/并发开关配置（进程内不可变对象）。"""

    return PerfSettings(
        perf_cache_enabled=_env_bool("PERF_CACHE_ENABLED", True),
        public_list_cache_seconds=_env_float("PUBLIC_LIST_CACHE_SECONDS", 5.0),
        monitor_summary_cache_seconds=_env_float("MONITOR_SUMMARY_CACHE_SECONDS", 5.0),
        knowledge_check_ttl_seconds=_env_float("KNOWLEDGE_CHECK_TTL_SECONDS", 1.0),
        query_pushdown_enabled=_env_bool("QUERY_PUSHDOWN_ENABLED", True),
        sqlite_busy_timeout_ms=_env_int("SQLITE_BUSY_TIMEOUT_MS", 5000, minimum=0),
        db_pool_size=_env_int("DB_POOL_SIZE", 10, minimum=1),
        db_max_overflow=_env_int("DB_MAX_OVERFLOW", 20, minimum=0),
        db_pool_timeout_seconds=_env_float("DB_POOL_TIMEOUT_SECONDS", 30.0, minimum=1.0),
        perf_cache_max_entries=_env_int("PERF_CACHE_MAX_ENTRIES", 512, minimum=16),
        perf_cache_max_bytes=_env_int("PERF_CACHE_MAX_BYTES", 64 * 1024 * 1024, minimum=1024 * 1024),
        rate_limit_enabled=_env_bool("RATE_LIMIT_ENABLED", True),
        rate_limit_requests_per_minute=_env_int("RATE_LIMIT_REQUESTS_PER_MINUTE", 12000, minimum=0),
        rate_limit_burst=_env_int("RATE_LIMIT_BURST", 1000, minimum=1),
        rate_limit_max_inflight=_env_int("RATE_LIMIT_MAX_INFLIGHT", 128, minimum=1),
    )


def reset_perf_settings_cache() -> None:
    """清空性能配置缓存（测试或运行期重新读取环境变量时使用）。"""

    get_perf_settings.cache_clear()
