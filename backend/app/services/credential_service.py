"""凭证与敏感字段处理服务。

职责边界：
- 仅从环境变量或独立未跟踪配置文件读取飞书/保研网凭证，返回值只在内存中使用，不落库、不写日志、不进接口响应；
- 检测数据源配置中的敏感键并拒绝写入（返回 422 `secret_field_not_allowed`）；
- 提供面向日志/错误消息/同步记录的文本脱敏函数 `redact_sensitive`；
- 向运营控制台提供“是否已配置 + 所需环境变量名”的只读状态，绝不返回凭证明文。
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError

logger = logging.getLogger("yantu.credentials")

# 敏感配置键名匹配：归一化小写并去除下划线后包含任一关键字即拒绝写入数据源 config
_SECRET_KEY_RE = re.compile(
    r"(password|passwd|pwd|secret|token|cookie|authorization|apikey|accesskey|privatekey|secretkey|bearer|credential|session|hash)",
    re.IGNORECASE,
)

# 常见凭证形态的文本脱敏模式（日志、错误消息、记录摘要等输出前统一清洗）
_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]+"), r"\1***"),
    (re.compile(r"(?i)((?:password|passwd|pwd|cookie|token|secret|authorization|api[_-]?key|hash)\s*[=:]\s*)[^\s,;&]+"), r"\1***"),
    (re.compile(r"(?i)((?:密码|口令|令牌|授权码|会话)\s*[:：=]\s*)[^\s,;&，；]+"), r"\1***"),
    (re.compile(r"(?i)((?:authorization|cookie|set-cookie)\s*[:=]\s*)[^\r\n]+"), r"\1***"),
    (re.compile(r"(?i)(sessionid|session_id|sid|ticket)=([^;\s]+)"), r"\1=***"),
]

# 数据源类型 -> 所需凭证环境变量名称（仅名称，供控制台展示“已配置/未配置”）
_SOURCE_CREDENTIAL_KEYS: dict[str, list[str]] = {
    "feishu_bitable": ["FEISHU_USER_ACCESS_TOKEN", "FEISHU_APP_ID", "FEISHU_APP_SECRET"],
    "feishu_doc": ["FEISHU_USER_ACCESS_TOKEN", "FEISHU_APP_ID", "FEISHU_APP_SECRET"],
    "baoyanwang": ["BAOYANWANG_COOKIE", "BAOYANWANG_USERNAME", "BAOYANWANG_PASSWORD", "BAOYANWANG_CONFIG_FILE"],
    "daoshipingjia": ["DAOSHISPINGJIA_GITHUB_LOGIN", "DAOSHISPINGJIA_GITHUB_PASSWORD"],
    "manual": [],
}


def _is_secret_key(key: str) -> bool:
    """判断配置键名是否属于敏感凭证键（大小写与下划线不敏感）。"""

    normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return bool(_SECRET_KEY_RE.search(normalized))


def assert_no_secret_fields(mapping: Any, path: str = "config") -> None:
    """递归检查配置字典中是否包含敏感键；出现时抛出 422 `secret_field_not_allowed`。

    仅校验键名，不回显键对应的值，避免把潜在凭证写入响应或日志。
    """

    if isinstance(mapping, dict):
        for key, value in mapping.items():
            if _is_secret_key(str(key)):
                raise AppError(
                    422,
                    "secret_field_not_allowed",
                    f"配置项 `{path}.{key}` 属于凭证类字段，禁止通过接口写入；请改用环境变量或独立配置文件注入",
                )
            assert_no_secret_fields(value, f"{path}.{key}")
    elif isinstance(mapping, list):
        for index, item in enumerate(mapping):
            assert_no_secret_fields(item, f"{path}[{index}]")


def sanitize_config(mapping: dict[str, Any] | None) -> dict[str, Any]:
    """校验并复制数据源非敏感配置：拒绝敏感键，返回仅含 JSON 可序列化值的字典。"""

    if not mapping:
        return {}
    if not isinstance(mapping, dict):
        raise AppError(422, "validation_error", "数据源 config 必须为对象")
    assert_no_secret_fields(mapping)
    try:
        json.dumps(mapping, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise AppError(422, "validation_error", "数据源 config 仅支持可 JSON 序列化的值") from exc
    return json.loads(json.dumps(mapping, ensure_ascii=False))


def redact_sensitive(text: str | None, secrets: list[str] | None = None) -> str | None:
    """对任意输出文本做凭证脱敏：替换 Bearer/密码/Cookie/Token 形态，并屏蔽已知凭证值。

    参数 `secrets` 为当前使用到的凭证值列表（如环境变量值），命中时整体替换为 `***`，
    确保即使上游异常消息包含凭证也不会进入同步记录、审计日志或接口响应。
    """

    if text is None:
        return None
    result = str(text)
    for secret in secrets or []:
        if secret and len(secret) >= 3:
            result = result.replace(secret, "***")
    for pattern, replacement in _REDACT_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def credential_status(source_type: str) -> dict[str, Any]:
    """返回指定数据源类型的凭证配置状态（不含任何凭证值）。

    响应字段：`configured` 是否已配置、`env_keys` 相关环境变量名称列表、`hint` 面向管理员的提示。
    """

    settings = get_settings()
    env_keys = _SOURCE_CREDENTIAL_KEYS.get(source_type, [])
    if source_type in {"feishu_bitable", "feishu_doc"}:
        configured = settings.feishu_configured
        hint = (
            "已配置飞书访问凭证（仅内存使用）"
            if configured
            else "未配置飞书凭证：请在服务器环境变量设置 FEISHU_APP_ID 与 FEISHU_APP_SECRET，或设置 FEISHU_USER_ACCESS_TOKEN"
        )
    elif source_type == "baoyanwang":
        configured = settings.baoyanwang_configured
        hint = (
            "已配置保研网访问凭证（仅内存使用）"
            if configured
            else "未配置保研网凭证：请设置 BAOYANWANG_COOKIE 或 BAOYANWANG_USERNAME/BAOYANWANG_PASSWORD，或通过 BAOYANWANG_CONFIG_FILE 指定未跟踪凭证文件"
        )
    elif source_type == "daoshipingjia":
        configured = settings.daoshipingjia_configured
        hint = (
            "已配置导师评价网运行时采集凭证（仅进程内存使用，不落库）；一键更新时将优先联网采集并保留失败前快照"
            if configured
            else "未配置运行时采集凭证：一键更新将直接读取并刷新已授权的脱敏快照；如需联网采集，请通过服务器进程环境变量注入 DAOSHISPINGJIA_GITHUB_LOGIN / DAOSHISPINGJIA_GITHUB_PASSWORD，控制台不会保存账号信息"
        )
    elif source_type == "manual":
        configured = True
        hint = "手工数据源无需外部凭证"
    else:
        configured = True
        hint = "手工数据源无需外部凭证"
    return {"configured": configured, "env_keys": env_keys, "hint": hint}


def feishu_credentials() -> dict[str, str]:
    """读取飞书凭证（仅内存）：用户访问令牌优先，否则使用应用 App ID/Secret 换取 tenant token。"""

    settings = get_settings()
    return {
        "user_access_token": settings.feishu_user_access_token.strip(),
        "app_id": settings.feishu_app_id.strip(),
        "app_secret": settings.feishu_app_secret.strip(),
    }


def active_secret_values() -> list[str]:
    """返回当前可用的凭证值列表，仅供 `redact_sensitive` 做精确屏蔽，不得输出或记录。"""

    settings = get_settings()
    values = [
        getattr(settings, "feishu_user_access_token", ""),
        getattr(settings, "feishu_app_secret", ""),
        getattr(settings, "llm_api_key", ""),
        getattr(settings, "llm_balance_api_key", ""),
        getattr(settings, "baoyanwang_username", ""),
        getattr(settings, "baoyanwang_password", ""),
        getattr(settings, "baoyanwang_cookie", ""),
        getattr(settings, "daoshipingjia_github_login", ""),
        getattr(settings, "daoshipingjia_github_password", ""),
        getattr(settings, "vote_site_api_token", ""),
        getattr(settings, "admin_password", ""),
        getattr(settings, "jwt_secret", ""),
        getattr(settings, "config_encryption_key", ""),
    ]
    # 独立凭证文件中的值同样纳入精确脱敏（读取失败静默忽略，不影响主流程）
    try:
        file_creds = load_baoyanwang_credentials()
        values.extend([file_creds.get("username"), file_creds.get("password"), file_creds.get("cookie")])
    except Exception:  # noqa: BLE001
        pass
    return [value for value in values if value and value.strip()]


def load_baoyanwang_credentials() -> dict[str, str]:
    """读取保研网凭证：环境变量优先，`BAOYANWANG_CONFIG_FILE` 作为补充（仅读取 username/password/cookie）。

    凭证文件应为未跟踪 JSON 对象，建议 chmod 600；读取失败不抛出含文件内容的异常，也不记录内容。
    返回 `{username, password, cookie}`（可能全为空，由调用方判定 credential_missing）。
    """

    settings = get_settings()
    creds = {
        "username": settings.baoyanwang_username.strip(),
        "password": settings.baoyanwang_password.strip(),
        "cookie": settings.baoyanwang_cookie.strip(),
    }
    config_file = settings.baoyanwang_config_file.strip()
    if config_file:
        try:
            path = Path(config_file).expanduser()
            if path.is_file():
                try:
                    mode = path.stat().st_mode & 0o777
                    if mode & 0o077:
                        logger.warning(
                            "BAOYANWANG_CONFIG_FILE 当前权限为 %o，建议 chmod 600 限制其他用户读取（不记录文件内容）",
                            mode,
                        )
                except OSError:
                    pass
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    creds["username"] = creds["username"] or str(data.get("username") or "").strip()
                    creds["password"] = creds["password"] or str(data.get("password") or "").strip()
                    creds["cookie"] = creds["cookie"] or str(data.get("cookie") or "").strip()
        except (OSError, ValueError):
            # 凭证文件不可读或格式错误：保持已从环境变量读取的值，由同步流程返回明确提示
            pass
    return creds


def validate_external_url(url: str, field: str = "url") -> str:
    """校验外部链接仅允许 http/https 且格式合法，防止 javascript:/data: 等危险协议进入跳转或存储。"""

    value = str(url or "").strip()
    if len(value) > 500:
        raise AppError(422, "invalid_url", f"{field} 长度不能超过 500 字符")
    if not value:
        raise AppError(422, "invalid_url", f"{field} 仅允许 http:// 或 https:// 链接")
    if any(ord(ch) < 32 or ch.isspace() for ch in value) or "\\" in value:
        raise AppError(422, "invalid_url", f"{field} 包含非法字符，仅允许 http:// 或 https:// 链接")
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise AppError(422, "invalid_url", f"{field} 仅允许 http:// 或 https:// 链接") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(422, "invalid_url", f"{field} 仅允许 http:// 或 https:// 链接")
    return value


def safe_public_url(url: str | None) -> str | None:
    """输出边界使用的安全链接清洗：非合法 http/https 链接返回 None，合法值原样返回。"""

    if not url:
        return None
    try:
        return validate_external_url(str(url))
    except AppError:
        return None
