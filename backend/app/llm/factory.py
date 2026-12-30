"""按配置选择大模型 provider，并在上游失败时自动改用 FallbackProvider。

读取环境变量 `LLM_PROVIDER`、`LLM_API_BASE`、`LLM_API_KEY`、`LLM_MODEL`：
仅当 provider=openai_compatible 且三项均非空才启用外部模型；否则使用本地知识库降级生成，
上游超时/5xx/解析失败也自动降级，绝不向调用方抛出网络异常，日志中不输出密钥。
"""
from __future__ import annotations

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.llm.base import LLMRequest, LLMResult
from app.llm.fallback import FallbackProvider
from app.llm.openai_compatible import OpenAICompatibleProvider


def is_llm_configured(settings: Settings | None = None) -> bool:
    """判断配置是否启用外部大模型（等价于 `settings.llm_configured`）。"""

    return (settings or get_settings()).llm_configured


def get_llm_provider(settings: Settings | None = None):
    """按配置选择 provider：凭证/模型未配置时返回 `FallbackProvider`，否则返回 `OpenAICompatibleProvider`。"""

    settings = settings or get_settings()
    if settings.llm_configured:
        return OpenAICompatibleProvider(settings=settings)
    return FallbackProvider()


async def complete_with_fallback(
    request: LLMRequest,
    settings: Settings | None = None,
    provider=None,
) -> LLMResult:
    """统一模型调用入口：未配置时以 `fallback_reason=not_configured` 直接走 Fallback；

    已配置时调用外部 provider，若结果降级或内容为空则改用 Fallback 模板并保留原因（upstream_error/timeout），
    同时回传 `truncated_context` 标记；不向上抛出异常。
    """

    settings = settings or get_settings()
    provider = provider or get_llm_provider(settings)
    # 未配置凭证/模型：直接走本地降级分支，标记 fallback_reason=not_configured
    if isinstance(provider, FallbackProvider):
        metadata = dict(request.metadata or {})
        metadata.setdefault("fallback_reason", "not_configured")
        request.metadata = metadata
        return await provider.complete(request)

    # 已配置外部模型：调用成功且正文非空则直接返回；否则改用 Fallback 并保留失败原因（upstream_error / timeout）
    result = await provider.complete(request)
    _record_usage_safely(result, request, settings)
    if not result.degraded and result.content.strip():
        result.truncated_context = bool((request.metadata or {}).get("truncated_context"))
        return result

    fallback = FallbackProvider()
    metadata = dict(request.metadata or {})
    metadata["fallback_reason"] = result.fallback_reason or "upstream_error"
    request.metadata = metadata
    fallback_result = await fallback.complete(request)
    fallback_result.fallback_reason = metadata["fallback_reason"]
    fallback_result.truncated_context = bool((request.metadata or {}).get("truncated_context"))
    return fallback_result


def _record_usage_safely(result: LLMResult, request: LLMRequest, settings: Settings) -> None:
    """记录外部模型调用用量；任何记录失败都静默降级，不阻塞或影响业务流程返回。"""

    try:
        from app.services import llm_usage_service

        llm_usage_service.record_usage(result, request, settings=settings)
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("yantu.llm").warning("模型调用用量记录失败（%s），已忽略", type(exc).__name__)
