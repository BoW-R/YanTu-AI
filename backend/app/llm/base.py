"""大模型适配层基础数据结构与协议。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class LLMMessage:
    """大模型对话消息结构：role（system/user/assistant）与 content。"""

    role: str
    content: str


@dataclass
class LLMRequest:
    """模型请求结构：messages 列表、可选 temperature/max_tokens、结构化输出与单次调用预算覆盖。"""

    messages: list[LLMMessage]
    temperature: float | None = None
    max_tokens: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    response_format: dict[str, Any] | None = None
    timeout_seconds: float | None = None
    max_retries: int | None = None


@dataclass
class LLMResult:
    """模型调用结果结构：content、provider、model、degraded、fallback_reason、notice、truncated_context。

    `fallback_reason` 取值：not_configured / upstream_error / timeout。
    """

    content: str
    provider: str
    model: str | None = None
    degraded: bool = False
    fallback_reason: str | None = None  # not_configured | upstream_error | timeout
    notice: str | None = None
    truncated_context: bool = False
    usage: dict[str, Any] | None = None
    latency_ms: int | None = None


class LLMProvider(Protocol):
    """大模型提供方协议：实现异步 `complete(request) -> LLMResult`。"""

    async def complete(self, request: LLMRequest) -> LLMResult:
        """执行一次补全请求；实现方必须返回 LLMResult（失败时返回 degraded 结果，不向路由抛出网络异常）。"""
        ...
