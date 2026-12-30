"""OpenAI 兼容 Chat Completions 适配器。失败时返回降级结果而非抛出异常。"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import httpx

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.llm.base import LLMRequest, LLMResult
from app.prompts import UPSTREAM_FALLBACK_NOTICE

logger = logging.getLogger("yantu.llm")


class OpenAICompatibleProvider:
    """OpenAI 兼容 `/chat/completions` 适配器：按配置发起 HTTP 请求，任何失败都返回降级结果而非抛异常。"""

    provider_name = "openai_compatible"

    def __init__(self, settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """初始化适配器：保存配置与可选 httpx transport（测试注入 MockTransport 用）。"""

        self.settings = settings or get_settings()
        self.transport = transport

    async def complete(self, request: LLMRequest) -> LLMResult:
        """调用外部 `/chat/completions` 接口：

        - 携带 `Authorization: Bearer <LLM_API_KEY>`（日志不输出密钥）；
        - 5xx/429 与超时/网络异常按 `LLM_MAX_RETRIES` 重试；
        - 4xx（非429）、解析失败或空内容直接返回 degraded 结果；成功返回 content/provider/model。
        """

        settings = self.settings
        model = settings.llm_model
        url = settings.llm_api_base.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature if request.temperature is not None else settings.llm_temperature,
            "max_tokens": request.max_tokens if request.max_tokens is not None else settings.llm_max_tokens,
        }
        if request.response_format:
            payload["response_format"] = request.response_format
        headers = {
            "Authorization": f"Bearer {settings.llm_api_key}",
            "Content-Type": "application/json",
        }

        settings_retries = max(0, int(settings.llm_max_retries))
        if request.max_retries is not None:
            retries = min(settings_retries, max(0, int(request.max_retries)))
        else:
            retries = settings_retries
        attempts = retries + 1
        request_timeout = float(request.timeout_seconds) if request.timeout_seconds is not None else None
        timeout_value = settings.llm_timeout_seconds
        if request_timeout is not None and request_timeout > 0:
            timeout_value = min(float(settings.llm_timeout_seconds), request_timeout)
        timeout_value = max(0.1, timeout_value)
        last_reason = "upstream_error"
        started = time.monotonic()
        for attempt in range(attempts):
            try:
                timeout = httpx.Timeout(timeout_value)
                async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
                    response = await client.post(url, json=payload, headers=headers)
                if response.status_code >= 500 or response.status_code == 429:
                    last_reason = "upstream_error"
                    if attempt < attempts - 1:
                        continue
                    logger.warning("LLM 上游返回状态码 %s，已降级", response.status_code)
                    return self._degraded(last_reason, self._elapsed_ms(started))
                if response.status_code >= 400:
                    logger.warning("LLM 上游拒绝请求（状态码 %s），已降级", response.status_code)
                    return self._degraded("upstream_error", self._elapsed_ms(started))
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    return self._degraded("upstream_error", self._elapsed_ms(started))
                return LLMResult(
                    content=content,
                    provider="openai_compatible",
                    model=model,
                    degraded=False,
                    fallback_reason=None,
                    notice=None,
                    usage=self._extract_usage(data, request, content),
                    latency_ms=self._elapsed_ms(started),
                )
            except httpx.TimeoutException:
                last_reason = "timeout"
                if attempt < attempts - 1:
                    continue
                logger.warning("LLM 上游请求超时，已降级")
                return self._degraded("timeout", self._elapsed_ms(started))
            except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
                last_reason = "upstream_error"
                if attempt < attempts - 1:
                    continue
                logger.warning("LLM 上游调用异常（%s），已降级", type(exc).__name__)
                return self._degraded("upstream_error", self._elapsed_ms(started))
        return self._degraded(last_reason, self._elapsed_ms(started))

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        """返回自开始以来的毫秒耗时（非负整数）。"""

        return max(0, int((time.monotonic() - started) * 1000))

    @staticmethod
    def _extract_usage(data: Any, request: LLMRequest, content: str) -> dict[str, Any]:
        """从上游响应解析 usage；缺失时按字符数估算并标记 is_estimated。"""

        usage_raw = data.get("usage") if isinstance(data, dict) else None
        prompt_tokens = completion_tokens = total_tokens = 0
        has_usage = False
        if isinstance(usage_raw, dict):
            try:
                prompt_tokens = int(usage_raw.get("prompt_tokens") or usage_raw.get("input_tokens") or 0)
                completion_tokens = int(
                    usage_raw.get("completion_tokens") or usage_raw.get("output_tokens") or 0
                )
                total_tokens = int(usage_raw.get("total_tokens") or (prompt_tokens + completion_tokens) or 0)
                has_usage = any(v > 0 for v in (prompt_tokens, completion_tokens, total_tokens))
            except (TypeError, ValueError):
                has_usage = False
        if has_usage:
            if total_tokens <= 0:
                total_tokens = prompt_tokens + completion_tokens
            return {
                "prompt_tokens": max(0, prompt_tokens),
                "completion_tokens": max(0, completion_tokens),
                "total_tokens": max(0, total_tokens),
                "is_estimated": False,
            }
        prompt_chars = sum(len(m.content or "") for m in request.messages)
        prompt_est = max(1, int(math.ceil(prompt_chars / 4))) if prompt_chars else 0
        completion_est = max(1, int(math.ceil(len(content or "") / 4)))
        return {
            "prompt_tokens": prompt_est,
            "completion_tokens": completion_est,
            "total_tokens": prompt_est + completion_est,
            "is_estimated": True,
        }

    def _degraded(self, reason: str, latency_ms: int | None = None) -> LLMResult:
        """构造降级 LLMResult（content 为空、degraded=True、带 fallback_reason 与降级提示），供 factory 转 Fallback。"""

        return LLMResult(
            content="",
            provider="openai_compatible",
            model=self.settings.llm_model,
            degraded=True,
            fallback_reason=reason,
            notice=UPSTREAM_FALLBACK_NOTICE,
            usage=None,
            latency_ms=latency_ms,
        )
