"""模型 API 用量服务：本地累计用量记录/聚合与服务商余额优先查询回退。

口径：
1. 优先查询管理员显式配置的模型服务商余额端点（`LLM_BALANCE_API_URL`，默认空不外呼）；
2. 未配置、请求失败或响应无法解析时回退平台本地累计用量并明确标注口径，绝不伪造剩余额度；
3. 记录只保存调用元数据与 token 数，不保存 prompt/响应正文、API Key 或 Authorization 头。
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import LLMUsageRecord, utcnow

logger = logging.getLogger("yantu.llm_usage")

_BALANCE_CACHE_TTL_OK = 60.0
_BALANCE_CACHE_TTL_FAIL = 30.0
_BALANCE_MAX_BYTES = 64 * 1024
_BALANCE_MAX_REDIRECTS = 3
_BALANCE_NOTICE_LOCAL = (
    "未配置模型服务商余额查询地址或查询失败，已回退为平台本地累计用量；"
    "本地累计仅代表本平台统计，不代表服务商账户总余额。"
)
_LOCAL_DEFINITION = (
    "平台本地累计用量仅统计本平台对已接入模型 API 的调用；"
    "响应未返回 usage 时按字符数估算并计为估算调用。"
)
_BALANCE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


def clear_balance_cache() -> None:
    """清空余额查询进程内缓存（测试与配置切换使用）。"""

    with _CACHE_LOCK:
        _BALANCE_CACHE.clear()


def _to_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _db_naive(value: datetime) -> datetime:
    return _to_utc(value).replace(tzinfo=None)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def record_usage(
    result: Any,
    request: Any = None,
    *,
    settings: Settings | None = None,
    latency_ms: int | None = None,
    request_id: str | None = None,
) -> str | None:
    """记录一次外部模型调用用量（独立短会话）；任何异常吞掉并仅记录不含密钥的告警。"""

    try:
        provider = str(getattr(result, "provider", "") or "")
        if provider != "openai_compatible":
            return None
        metadata = dict(getattr(request, "metadata", None) or {}) if request is not None else {}
        feature = str(metadata.get("feature") or "chat")[:64]
        degraded = bool(getattr(result, "degraded", False))
        usage = getattr(result, "usage", None)
        prompt_tokens = completion_tokens = total_tokens = 0
        is_estimated = False
        if isinstance(usage, dict) and not degraded:
            try:
                prompt_tokens = max(0, int(usage.get("prompt_tokens") or 0))
                completion_tokens = max(0, int(usage.get("completion_tokens") or 0))
                total_tokens = max(0, int(usage.get("total_tokens") or (prompt_tokens + completion_tokens) or 0))
                if total_tokens <= 0:
                    total_tokens = prompt_tokens + completion_tokens
                is_estimated = bool(usage.get("is_estimated"))
            except (TypeError, ValueError):
                prompt_tokens = completion_tokens = total_tokens = 0
        model = getattr(result, "model", None) or (getattr(settings, "llm_model", None) if settings else None)
        resolved_latency = latency_ms if latency_ms is not None else getattr(result, "latency_ms", None)
        rec = LLMUsageRecord(
            provider=provider,
            model=str(model)[:128] if model else None,
            feature=feature,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            is_estimated=is_estimated,
            degraded=degraded,
            fallback_reason=getattr(result, "fallback_reason", None),
            latency_ms=int(resolved_latency) if resolved_latency is not None else None,
            request_id=(request_id or metadata.get("request_id") or None),
        )
        from app.db.session import get_session_factory

        session = get_session_factory()()
        try:
            session.add(rec)
            session.commit()
            return rec.id
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("模型用量记录写入失败（%s），已忽略，不影响业务响应", type(exc).__name__)
        return None


def _empty_bucket() -> dict[str, int]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "estimated_calls": 0,
    }


def aggregate_local_usage(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """聚合平台本地模型调用用量：今日/近 7 日/近 30 日/总计/by_model/last_call_at（UTC 自然日）。"""

    current = _to_utc(now) or _utcnow()
    today_start = _db_naive(datetime(current.year, current.month, current.day, tzinfo=timezone.utc))
    start_7d = _db_naive(current - timedelta(days=7))
    start_30d = _db_naive(current - timedelta(days=30))

    def bucket(start: datetime | None) -> dict[str, int]:
        conditions = [LLMUsageRecord.created_at >= start] if start is not None else []
        row = db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LLMUsageRecord.prompt_tokens), 0),
                func.coalesce(func.sum(LLMUsageRecord.completion_tokens), 0),
                func.coalesce(func.sum(LLMUsageRecord.total_tokens), 0),
                func.coalesce(func.sum(case((LLMUsageRecord.is_estimated.is_(True), 1), else_=0)), 0),
            )
            .select_from(LLMUsageRecord)
            .where(*conditions)
        ).one()
        return {
            "calls": int(row[0] or 0),
            "prompt_tokens": int(row[1] or 0),
            "completion_tokens": int(row[2] or 0),
            "total_tokens": int(row[3] or 0),
            "estimated_calls": int(row[4] or 0),
        }

    by_model_rows = db.execute(
        select(
            LLMUsageRecord.model,
            func.count(),
            func.coalesce(func.sum(LLMUsageRecord.total_tokens), 0),
        )
        .select_from(LLMUsageRecord)
        .group_by(LLMUsageRecord.model)
        .order_by(func.coalesce(func.sum(LLMUsageRecord.total_tokens), 0).desc())
    ).all()
    last_call = db.scalar(select(func.max(LLMUsageRecord.created_at)))
    last_call_utc = _to_utc(last_call)
    return {
        "today": bucket(today_start),
        "last_7d": bucket(start_7d),
        "last_30d": bucket(start_30d),
        "total": bucket(None),
        "by_model": [
            {
                "model": str(model or "unknown"),
                "calls": int(calls or 0),
                "total_tokens": int(tokens or 0),
            }
            for model, calls, tokens in by_model_rows
        ],
        "last_call_at": last_call_utc.isoformat() if last_call_utc else None,
        "definition": _LOCAL_DEFINITION,
    }


def _empty_local_usage() -> dict[str, Any]:
    return {
        "today": _empty_bucket(),
        "last_7d": _empty_bucket(),
        "last_30d": _empty_bucket(),
        "total": _empty_bucket(),
        "by_model": [],
        "last_call_at": None,
        "definition": _LOCAL_DEFINITION,
    }


def _resolve_host_ips(host: str) -> list[str]:
    """解析主机名全部 IPv4/IPv6 地址；测试可 monkeypatch 此函数。"""

    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in ips:
            ips.append(addr)
    return ips


def is_public_address(ip_text: str) -> bool:
    """判断地址是否属于公网可路由地址（拒绝私网/回环/链路本地/多播/保留/CGNAT）。"""

    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return bool(ip.is_global)


def _safe_balance_url(url: str) -> tuple[str | None, str | None]:
    """校验余额查询 URL 协议/认证信息/主机并做 DNS 解析与公网地址检查。返回 (url, error_code)。"""

    try:
        parsed = urlparse(url)
    except ValueError:
        return None, "invalid_url"
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None, "invalid_url"
    if parsed.username or parsed.password:
        return None, "invalid_url"
    host = parsed.hostname.strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        return None, "blocked_host"
    try:
        ips = _resolve_host_ips(host)
    except Exception:  # noqa: BLE001
        return None, "dns_error"
    if not ips or not all(is_public_address(ip) for ip in ips):
        return None, "blocked_host"
    return url, None


def _local_balance(error_code: str | None, queried_at: str) -> dict[str, Any]:
    return {
        "available": False,
        "source": "local",
        "remaining": None,
        "total": None,
        "used": None,
        "currency": None,
        "queried_at": queried_at,
        "error_code": error_code,
        "notice": _BALANCE_NOTICE_LOCAL,
    }


def _to_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def parse_balance_payload(data: Any) -> dict[str, Any] | None:
    """宽松解析常见余额/剩余额度响应字段；无法识别返回 None。"""

    if not isinstance(data, dict):
        return None
    containers = [data]
    if isinstance(data.get("data"), dict):
        containers.append(data["data"])
    remaining = total = used = None
    currency: str | None = None
    for box in containers:
        if remaining is None:
            for key in ("remaining", "remaining_quota", "available_balance", "balance"):
                value = _to_number(box.get(key))
                if value is not None:
                    remaining = value
                    break
        for key in ("total", "total_credit", "total_granted"):
            value = _to_number(box.get(key))
            if value is not None:
                total = value
                break
        for key in ("used", "used_quota", "total_used"):
            value = _to_number(box.get(key))
            if value is not None:
                used = value
                break
        if currency is None and isinstance(box.get("currency"), str) and box.get("currency").strip():
            currency = box["currency"].strip()[:16]
        balance_infos = box.get("balance_infos")
        if isinstance(balance_infos, list) and balance_infos:
            sum_remaining = 0.0
            found = False
            currencies: list[str] = []
            for item in balance_infos:
                if not isinstance(item, dict):
                    continue
                value = _to_number(item.get("total_balance"))
                if value is None:
                    parts = [
                        _to_number(item.get("topped_up_balance")),
                        _to_number(item.get("granted_balance")),
                    ]
                    if any(p is not None for p in parts):
                        value = sum(p or 0.0 for p in parts)
                if value is not None:
                    sum_remaining += value
                    found = True
                if isinstance(item.get("currency"), str) and item["currency"].strip():
                    if item["currency"].strip() not in currencies:
                        currencies.append(item["currency"].strip())
            if found and remaining is None:
                remaining = sum_remaining
                if total is None:
                    total = sum_remaining
                if currencies:
                    currency = "/".join(currencies)[:32]
        if remaining is None and total is not None and used is not None:
            remaining = total - used
        if remaining is None:
            value = _to_number(box.get("total_balance"))
            if value is not None:
                remaining = value
                if total is None:
                    total = value
    if remaining is None:
        return None
    if used is None and total is not None:
        used = max(0.0, total - remaining)
    return {
        "remaining": remaining,
        "total": total,
        "used": used,
        "currency": currency,
    }


def _get_balance_client(settings: Settings, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """构造余额查询 HTTP 客户端（测试可 monkeypatch 此函数注入 MockTransport）。"""

    timeout = getattr(settings, "llm_balance_timeout_seconds", 5.0) or 5.0
    return httpx.Client(timeout=timeout, follow_redirects=False, transport=transport)


def _fetch_balance_json(
    url: str, api_key: str, settings: Settings, transport: httpx.BaseTransport | None = None
) -> tuple[Any | None, str | None]:
    """执行余额 GET 请求：同主机最多 3 次重定向、响应 ≤64KB、仅 2xx。返回 (json, error_code)。"""

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    current_url = url
    origin_host = urlparse(url).hostname
    try:
        client = _get_balance_client(settings, transport=transport)
        with client:
            for _ in range(_BALANCE_MAX_REDIRECTS + 1):
                safe_url, error = _safe_balance_url(current_url)
                if error or not safe_url:
                    return None, error or "invalid_url"
                with client.stream("GET", current_url, headers=headers) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            return None, "redirect_error"
                        target = urljoin(current_url, location)
                        parsed_target = urlparse(target)
                        if parsed_target.hostname != origin_host:
                            return None, "cross_host_redirect"
                        current_url = target
                        continue
                    if not 200 <= response.status_code < 300:
                        return None, "http_error"
                    length_header = response.headers.get("content-length")
                    if length_header:
                        try:
                            if int(length_header) > _BALANCE_MAX_BYTES:
                                return None, "response_too_large"
                        except ValueError:
                            pass
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > _BALANCE_MAX_BYTES:
                            return None, "response_too_large"
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    try:
                        return json.loads(body.decode("utf-8")), None
                    except (ValueError, UnicodeDecodeError):
                        return None, "invalid_json"
            return None, "too_many_redirects"
    except httpx.TimeoutException:
        return None, "timeout"
    except httpx.HTTPError:
        return None, "network_error"
    except Exception:  # noqa: BLE001
        return None, "query_failed"


def query_provider_balance(
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """查询模型服务商余额/剩余额度；未配置或任何失败均返回本地回退口径，不抛出异常。"""

    from app.services.runtime_config_service import get_effective_settings

    settings = settings or get_effective_settings()
    queried_at = _utcnow().isoformat()
    url = (getattr(settings, "llm_balance_api_url", "") or "").strip()
    if not url:
        return _local_balance("balance_not_configured", queried_at)
    safe_url, error = _safe_balance_url(url)
    if error or not safe_url:
        return _local_balance(error or "invalid_url", queried_at)
    api_key = (
        getattr(settings, "llm_balance_api_key", "") or ""
    ).strip() or (getattr(settings, "llm_api_key", "") or "").strip()
    data, fetch_error = _fetch_balance_json(safe_url, api_key, settings, transport=transport)
    if fetch_error:
        return _local_balance(fetch_error, queried_at)
    parsed = parse_balance_payload(data)
    if not parsed:
        return _local_balance("invalid_response", queried_at)
    return {
        "available": True,
        "source": "provider",
        "remaining": parsed["remaining"],
        "total": parsed["total"],
        "used": parsed["used"],
        "currency": parsed["currency"],
        "queried_at": queried_at,
        "error_code": None,
        "notice": "已读取模型服务商返回的余额/剩余额度；具体口径以服务商接口为准。",
    }


def _cache_key(settings: Settings) -> str:
    raw = "|".join(
        [
            str(getattr(settings, "llm_balance_api_url", "") or ""),
            str(getattr(settings, "llm_balance_api_key", "") or ""),
            str(getattr(settings, "llm_balance_timeout_seconds", "") or ""),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_cached_balance(settings: Settings, *, ignore_expiry: bool = False) -> dict[str, Any] | None:
    key = _cache_key(settings)
    with _CACHE_LOCK:
        item = _BALANCE_CACHE.get(key)
    if item is None:
        return None
    expires_at, payload = item
    if not ignore_expiry and expires_at <= time.monotonic():
        return None
    return dict(payload)


def _store_balance_cache(settings: Settings, payload: dict[str, Any]) -> None:
    ttl = _BALANCE_CACHE_TTL_OK if payload.get("available") else _BALANCE_CACHE_TTL_FAIL
    with _CACHE_LOCK:
        _BALANCE_CACHE[_cache_key(settings)] = (time.monotonic() + ttl, dict(payload))


def get_usage_summary(
    db: Session,
    *,
    allow_network: bool = True,
    refresh: bool = False,
) -> dict[str, Any]:
    """组合服务商余额（可缓存/可回退）与平台本地累计用量；绝不向调用方抛异常。"""

    from app.services.runtime_config_service import get_effective_settings

    try:
        settings = get_effective_settings()
    except Exception:  # noqa: BLE001
        settings = None
    configured = bool(getattr(settings, "llm_configured", False)) if settings else False
    provider = str(getattr(settings, "llm_provider", "disabled") or "disabled") if settings else "disabled"
    model = str(getattr(settings, "llm_model", "") or "") or None
    try:
        local_usage = aggregate_local_usage(db)
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        local_usage = _empty_local_usage()

    balance: dict[str, Any]
    try:
        if settings is None:
            balance = _local_balance("balance_not_configured", _utcnow().isoformat())
        else:
            url_configured = bool((getattr(settings, "llm_balance_api_url", "") or "").strip())
            if allow_network:
                cached = None if refresh else _get_cached_balance(settings)
                if cached is not None:
                    balance = cached
                else:
                    balance = query_provider_balance(settings)
                    _store_balance_cache(settings, balance)
            else:
                cached = _get_cached_balance(settings, ignore_expiry=True)
                if cached is not None:
                    balance = cached
                else:
                    balance = _local_balance(
                        "balance_not_queried" if url_configured else "balance_not_configured",
                        _utcnow().isoformat(),
                    )
    except Exception:  # noqa: BLE001
        balance = _local_balance("query_failed", _utcnow().isoformat())
    return {
        "configured": configured,
        "provider": provider,
        "model": model,
        "balance": balance,
        "local_usage": local_usage,
    }


def overview_usage_summary(db: Session) -> dict[str, Any]:
    """概览页使用的轻量用量摘要：不主动外呼余额端点，仅读缓存与本地累计。"""

    full = get_usage_summary(db, allow_network=False)
    local = full.get("local_usage") or _empty_local_usage()
    return {
        "configured": full.get("configured", False),
        "provider": full.get("provider", "disabled"),
        "model": full.get("model"),
        "balance": full.get("balance"),
        "local_usage": {
            "today": local.get("today", _empty_bucket()),
            "total": local.get("total", _empty_bucket()),
            "last_call_at": local.get("last_call_at"),
            "definition": local.get("definition", _LOCAL_DEFINITION),
        },
    }
