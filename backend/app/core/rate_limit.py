"""高成本公开只读接口的轻量限流与并发闸门（内存令牌桶，默认阈值高，可配置关闭）。

仅对 GET 公开知识检索与运营监控概览生效；按 (客户端标识, 路径) 令牌桶限量并限制同路径在途请求数，
超限返回统一错误结构 `{error: {code, message}}` 与 `Retry-After` 头，不泄露内部信息。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi.responses import JSONResponse

from app.core.perf_settings import get_perf_settings
from app.core.errors import error_body

_PROTECTED_PREFIXES = (
    "/api/knowledge/entries",
    "/api/knowledge/curated-links",
    "/api/knowledge/reviews",
    "/api/knowledge/experience-links",
    "/api/knowledge/policies",
    "/api/knowledge/mentors",
    "/api/admin/monitor/summary",
)


class RateLimitMiddleware:
    """ASGI 轻量令牌桶 + 在途并发闸门中间件。"""

    def __init__(self, app, settings: Any | None = None) -> None:
        self.app = app
        self.settings = settings or get_perf_settings()
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._inflight: dict[str, int] = {}

    def _is_protected(self, path: str) -> bool:
        return any(path == prefix or path.startswith(prefix + "/") for prefix in _PROTECTED_PREFIXES)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "GET":
            await self.app(scope, receive, send)
            return
        settings = self.settings
        if not bool(getattr(settings, "rate_limit_enabled", True)):
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not self._is_protected(path):
            await self.app(scope, receive, send)
            return
        rate_per_minute = max(0.0, float(getattr(settings, "rate_limit_requests_per_minute", 0) or 0))
        burst = max(1.0, float(getattr(settings, "rate_limit_burst", 1) or 1))
        max_inflight = max(1, int(getattr(settings, "rate_limit_max_inflight", 128) or 128))
        client = scope.get("client") or ("unknown", 0)
        client_key = str(client[0]) if client else "unknown"
        bucket_key = (client_key, path)
        now = time.monotonic()
        rejected_reason: str | None = None
        with self._lock:
            if len(self._buckets) > 2048:
                self._buckets.clear()
            tokens, last = self._buckets.get(bucket_key, (burst, now))
            refill = (rate_per_minute / 60.0) * max(0.0, now - last) if rate_per_minute > 0 else 0.0
            tokens = min(burst, tokens + refill)
            if rate_per_minute > 0 and tokens < 1.0:
                rejected_reason = "rate_limited"
                self._buckets[bucket_key] = (tokens, now)
            else:
                tokens = max(0.0, tokens - 1.0)
                self._buckets[bucket_key] = (tokens, now)
                current_inflight = self._inflight.get(path, 0) + 1
                if current_inflight > max_inflight:
                    rejected_reason = "service_busy"
                else:
                    self._inflight[path] = current_inflight
        if rejected_reason is not None:
            if rejected_reason == "rate_limited":
                status_code = 429
                code = "rate_limited"
                message = "请求过于频繁，请稍后重试"
            else:
                status_code = 503
                code = "service_busy"
                message = "服务繁忙，请稍后重试"
            response = JSONResponse(
                status_code=status_code,
                content=error_body(code, message),
                headers={"Retry-After": "1"},
            )
            await response(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            with self._lock:
                remaining = self._inflight.get(path, 1) - 1
                if remaining <= 0:
                    self._inflight.pop(path, None)
                else:
                    self._inflight[path] = remaining
