"""运行期配置服务：运营控制台写入全部客户端运行配置并持久化到 `runtime_configs`。

约定：
- 非密钥配置保存 JSON 原值；密钥类配置仅保存 Fernet 密文（`v1:<token>`），接口/日志/审计绝不回显明文；
- 读取优先级：数据库 `runtime_configs` > 环境变量/`.env`（`Settings` 基础值）> 代码默认值；
- 密钥类配置只由服务端在内存解密使用；`CONFIG_ENCRYPTION_KEY` 仅从环境变量提供，不出现在任何接口响应；
- 写入失败不产生部分提交，整请求单事务；写入后立即清空运行配置缓存并刷新受影响的服务。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import DEFAULT_JWT_SECRET, Settings, get_settings
from app.core.errors import AppError
from app.db.models import AdminUser, RuntimeConfig, utcnow

logger = logging.getLogger("yantu.runtime_config")

_FERNET_PREFIX = "v1:"
_HKDF_SALT = b"yantu-runtime-config-v1"
_HKDF_INFO = b"fernet-key"
_ADMIN_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
_VOTE_SUBMIT_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]*$")
_VOTE_SUBMIT_ID_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,3}$")


@dataclass(frozen=True)
class ConfigSpec:
    """单个运行配置项的元数据与校验规则。"""

    key: str
    group: str
    label: str
    kind: str = "string"  # string | int | float | bool
    secret: bool = False
    writeable: bool = True
    restart_required: bool = False
    special: str | None = None  # admin_username | admin_password


GROUPS: list[tuple[str, str]] = [
    ("llm", "模型服务"),
    ("feishu", "飞书知识库"),
    ("baoyanwang", "保研网同步"),
    ("vote_site", "定位求助站点"),
    ("vote_explore", "定位总览接入"),
    ("crawl", "一键抓取更新"),
    ("policy_verify", "定位政策核验"),
    ("sync", "同步调度"),
    ("app", "展示与业务"),
    ("security", "认证与安全"),
    ("infra", "基础设施（只读）"),
]

_SPEC_LIST: list[ConfigSpec] = [
    # 模型服务
    ConfigSpec("llm_provider", "llm", "模型提供方"),
    ConfigSpec("llm_api_base", "llm", "模型 API 地址"),
    ConfigSpec("llm_api_key", "llm", "模型 API Key", secret=True),
    ConfigSpec("llm_model", "llm", "模型名称"),
    ConfigSpec("llm_timeout_seconds", "llm", "请求超时（秒）", kind="float"),
    ConfigSpec("llm_max_tokens", "llm", "生成 Token 上限", kind="int"),
    ConfigSpec("llm_temperature", "llm", "采样温度", kind="float"),
    ConfigSpec("llm_max_retries", "llm", "失败重试次数", kind="int"),
    ConfigSpec("llm_balance_api_url", "llm", "余额查询 API 地址（可选）"),
    ConfigSpec("llm_balance_api_key", "llm", "余额查询 API Key（可选）", secret=True),
    ConfigSpec("llm_balance_timeout_seconds", "llm", "余额查询超时（秒）", kind="float"),
    # 飞书
    ConfigSpec("feishu_app_id", "feishu", "飞书 App ID"),
    ConfigSpec("feishu_app_secret", "feishu", "飞书 App Secret", secret=True),
    ConfigSpec("feishu_user_access_token", "feishu", "飞书用户访问令牌", secret=True),
    ConfigSpec("feishu_bitable_url", "feishu", "飞书多维表格链接"),
    ConfigSpec("feishu_doc_url", "feishu", "飞书云文档链接"),
    ConfigSpec("feishu_bitable_table_id", "feishu", "指定数据表 ID"),
    ConfigSpec("feishu_timeout_seconds", "feishu", "请求超时（秒）", kind="float"),
    ConfigSpec("feishu_connect_timeout_seconds", "feishu", "连接超时（秒）", kind="float"),
    ConfigSpec("feishu_max_retries", "feishu", "失败重试次数", kind="int"),
    ConfigSpec("feishu_max_pages", "feishu", "分页上限", kind="int"),
    ConfigSpec("feishu_max_tables", "feishu", "数据表上限", kind="int"),
    # 保研网
    ConfigSpec("baoyanwang_base_url", "baoyanwang", "站点地址"),
    ConfigSpec("baoyanwang_username", "baoyanwang", "登录账号", secret=True),
    ConfigSpec("baoyanwang_password", "baoyanwang", "登录密码", secret=True),
    ConfigSpec("baoyanwang_cookie", "baoyanwang", "登录 Cookie", secret=True),
    ConfigSpec("baoyanwang_sync_enabled", "baoyanwang", "默认任务启用同步", kind="bool"),
    ConfigSpec("baoyanwang_sync_interval_minutes", "baoyanwang", "默认同步间隔（分钟）", kind="int"),
    ConfigSpec("baoyanwang_timeout_seconds", "baoyanwang", "请求超时（秒）", kind="float"),
    ConfigSpec("baoyanwang_max_items", "baoyanwang", "单次同步条数上限", kind="int"),
    ConfigSpec("baoyanwang_allow_insecure_login", "baoyanwang", "允许明文 HTTP 登录", kind="bool"),
    ConfigSpec("baoyanwang_config_file", "baoyanwang", "独立凭证文件路径", writeable=False),
    # 定位求助站点
    ConfigSpec("vote_site_url", "vote_site", "目标站点地址"),
    ConfigSpec("vote_site_mode", "vote_site", "接入模式"),
    ConfigSpec("vote_site_api_url", "vote_site", "公开接口地址"),
    ConfigSpec("vote_site_api_token", "vote_site", "公开接口令牌", secret=True),
    ConfigSpec("vote_site_timeout_seconds", "vote_site", "请求超时（秒）", kind="float"),
    # 定位总览接入
    ConfigSpec("vote_explore_base_url", "vote_explore", "vote 站点基地址"),
    ConfigSpec("vote_explore_enabled", "vote_explore", "启用定位总览接入", kind="bool"),
    ConfigSpec("vote_explore_timeout_seconds", "vote_explore", "上游请求超时（秒）", kind="float"),
    ConfigSpec("vote_explore_cache_seconds", "vote_explore", "列表缓存秒数", kind="int"),
    ConfigSpec("vote_explore_session_ttl_minutes", "vote_explore", "会话有效期（分钟）", kind="int"),
    ConfigSpec(
        "vote_explore_submit_adapter",
        "vote_explore",
        "投稿转发适配器（generic_json；设 disabled 可关闭）",
    ),
    ConfigSpec(
        "vote_explore_submit_path",
        "vote_explore",
        "投稿转发接口相对路径（默认 /api/submissions）",
    ),
    ConfigSpec(
        "vote_explore_submit_id_field",
        "vote_explore",
        "投稿响应编号字段（点号路径，默认 id）",
    ),
    # 一键抓取更新
    ConfigSpec("crawl_enabled", "crawl", "启用一键抓取更新", kind="bool"),
    ConfigSpec("crawl_target_schools", "crawl", "默认目标院校（逗号分隔）"),
    ConfigSpec("crawl_suda_college_sites", "crawl", "苏大各学院官网入口（JSON 数组）"),
    ConfigSpec("crawl_official_domains_file", "crawl", "官方域名白名单文件路径"),
    ConfigSpec("crawl_max_candidates", "crawl", "单次抓取最大候选数", kind="int"),
    ConfigSpec("crawl_timeout_seconds", "crawl", "抓取请求超时（秒）", kind="float"),
    ConfigSpec("crawl_max_pages_per_site", "crawl", "单站点最大抓取页数", kind="int"),
    # 定位政策核验
    ConfigSpec("policy_verify_online_enabled", "policy_verify", "启用学院政策官网核验", kind="bool"),
    ConfigSpec("policy_verify_timeout_seconds", "policy_verify", "核验请求超时（秒）", kind="float"),
    ConfigSpec("policy_verify_max_candidates", "policy_verify", "单学院候选链接上限", kind="int"),
    ConfigSpec("policy_verify_max_pages_per_college", "policy_verify", "单学院核验页面上限", kind="int"),
    ConfigSpec("policy_verify_cache_ttl_hours", "policy_verify", "核验缓存有效期（小时）", kind="int"),
    ConfigSpec("policy_verify_total_budget_seconds", "policy_verify", "单次定位在线核验总预算（秒）", kind="float"),
    ConfigSpec("policy_verify_max_online_colleges", "policy_verify", "单次定位最多在线尝试学院数", kind="int"),
    ConfigSpec("policy_verify_college_budget_seconds", "policy_verify", "单学院在线核验子预算（秒）", kind="float"),
    ConfigSpec("positioning_llm_decision_timeout_seconds", "llm", "定位模型判定超时（秒）", kind="float"),
    ConfigSpec("positioning_llm_narrative_timeout_seconds", "llm", "定位解释文案超时（秒）", kind="float"),
    # 同步调度
    ConfigSpec("sync_scheduler_enabled", "sync", "启用后台调度器", kind="bool"),
    ConfigSpec("sync_scheduler_poll_seconds", "sync", "调度轮询间隔（秒）", kind="int"),
    ConfigSpec("sync_default_interval_minutes", "sync", "默认同步间隔（分钟）", kind="int"),
    # 展示与业务
    ConfigSpec("app_name", "app", "应用名称"),
    ConfigSpec("app_version", "app", "应用版本", writeable=False),
    ConfigSpec("current_year", "app", "业务年份（0 为当年）", kind="int"),
    ConfigSpec("contact_visibility", "app", "联系方式可见策略"),
    ConfigSpec("cors_origins", "app", "跨域来源（逗号分隔）", restart_required=True),
    ConfigSpec("max_request_body_bytes", "app", "请求体上限（字节）", kind="int", restart_required=True),
    # 认证与安全
    ConfigSpec("jwt_secret", "security", "JWT 签名密钥", secret=True),
    ConfigSpec("jwt_expire_days", "security", "学生令牌有效期（天）", kind="int"),
    ConfigSpec("admin_username", "security", "管理员用户名", special="admin_username"),
    ConfigSpec("admin_password", "security", "管理员密码", secret=True, special="admin_password"),
    ConfigSpec("admin_token_expire_hours", "security", "管理员令牌有效期（小时）", kind="int"),
    # 基础设施（只读）
    ConfigSpec("database_url", "infra", "数据库地址", writeable=False),
    ConfigSpec("knowledge_dir", "infra", "知识库目录", writeable=False),
    ConfigSpec("curated_links_file", "infra", "精选链接种子文件", writeable=False),
]

SPEC_BY_KEY: dict[str, ConfigSpec] = {spec.key: spec for spec in _SPEC_LIST}
# 隐藏配置：仅环境变量提供，绝不出现在接口响应或可写清单中
HIDDEN_CONFIG_KEYS = {"config_encryption_key"}

_INT_RANGES: dict[str, tuple[int, int]] = {
    "jwt_expire_days": (1, 30),
    "llm_max_tokens": (1, 32768),
    "llm_max_retries": (0, 5),
    "feishu_max_retries": (0, 5),
    "feishu_max_pages": (1, 200),
    "feishu_max_tables": (1, 100),
    "baoyanwang_sync_interval_minutes": (5, 525600),
    "baoyanwang_max_items": (1, 1000),
    "vote_explore_cache_seconds": (0, 3600),
    "vote_explore_session_ttl_minutes": (5, 1440),
    "sync_scheduler_poll_seconds": (10, 3600),
    "sync_default_interval_minutes": (5, 525600),
    "max_request_body_bytes": (1024, 20_971_520),
    "admin_token_expire_hours": (1, 720),
    "current_year": (0, 2100),
    "crawl_max_candidates": (1, 100),
    "crawl_max_pages_per_site": (1, 50),
    "policy_verify_max_candidates": (1, 20),
    "policy_verify_max_pages_per_college": (1, 10),
    "policy_verify_cache_ttl_hours": (1, 720),
    "policy_verify_max_online_colleges": (1, 40),
}
_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "llm_timeout_seconds": (1.0, 600.0),
    "llm_temperature": (0.0, 2.0),
    "llm_balance_timeout_seconds": (1.0, 30.0),
    "crawl_timeout_seconds": (1.0, 60.0),
    "policy_verify_timeout_seconds": (1.0, 30.0),
    "policy_verify_total_budget_seconds": (3.0, 30.0),
    "policy_verify_college_budget_seconds": (1.0, 15.0),
    "positioning_llm_decision_timeout_seconds": (1.0, 20.0),
    "positioning_llm_narrative_timeout_seconds": (1.0, 30.0),
    "feishu_timeout_seconds": (1.0, 600.0),
    "feishu_connect_timeout_seconds": (1.0, 600.0),
    "baoyanwang_timeout_seconds": (1.0, 600.0),
    "vote_site_timeout_seconds": (1.0, 600.0),
    "vote_explore_timeout_seconds": (1.0, 600.0),
}
_URL_KEYS_OPTIONAL = {
    "llm_api_base": {"http", "https"},
    "llm_balance_api_url": {"http", "https"},
    "feishu_bitable_url": {"http", "https"},
    "feishu_doc_url": {"http", "https"},
    "vote_site_url": {"http", "https"},
    "vote_site_api_url": {"http", "https"},
}
_URL_KEYS_REQUIRED = {
    "baoyanwang_base_url": {"http", "https"},
    "vote_explore_base_url": {"https"},
}

_revision = 0
_cache_lock = threading.Lock()
_effective_cache: tuple[tuple[str, int], Settings] | None = None


def invalidate_runtime_cache() -> None:
    """递增运行配置版本并清空有效配置缓存（写入/清除/测试重置后调用）。"""

    global _revision, _effective_cache
    with _cache_lock:
        _revision += 1
        _effective_cache = None


def get_config_revision() -> int:
    """返回运行配置版本号（无锁读取），供响应/映射缓存键判断配置是否变化。"""

    return _revision


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _fernet_info() -> tuple[Fernet | None, str]:
    """解析服务端加密实现：优先 `CONFIG_ENCRYPTION_KEY`，否则由稳定强 `JWT_SECRET` 派生。"""

    base = get_settings()
    env_key = (base.config_encryption_key or "").strip()
    if env_key:
        try:
            return Fernet(env_key.encode("ascii")), "env_key"
        except Exception:  # noqa: BLE001
            logger.warning("CONFIG_ENCRYPTION_KEY 格式无效，尝试由稳定 JWT_SECRET 派生运行配置加密密钥")
    jwt_secret = (base.jwt_secret or "").strip()
    if jwt_secret and jwt_secret != DEFAULT_JWT_SECRET and len(jwt_secret) >= 32:
        raw = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_HKDF_SALT,
            info=_HKDF_INFO,
        ).derive(jwt_secret.encode("utf-8"))
        return Fernet(base64.urlsafe_b64encode(raw)), "derived_from_jwt_secret"
    return None, "unavailable"


def encryption_status() -> dict[str, Any]:
    """返回加密能力状态（不包含密钥值、长度或前后缀）。"""

    fernet, mode = _fernet_info()
    return {"ready": fernet is not None, "mode": mode}


def _encrypt_secret(value: str) -> str:
    fernet, _mode = _fernet_info()
    if fernet is None:
        raise AppError(503, "config_encryption_unavailable", "服务端加密密钥不可用，暂时无法保存密钥类配置")
    token = fernet.encrypt(value.encode("utf-8")).decode("ascii")
    return f"{_FERNET_PREFIX}{token}"


def _decrypt_secret(ciphertext: str | None, key: str) -> str | None:
    if not ciphertext or not ciphertext.startswith(_FERNET_PREFIX):
        return None
    fernet, _mode = _fernet_info()
    if fernet is None:
        logger.warning("运行配置密钥行 `%s` 无法解密：服务端加密密钥不可用", key)
        return None
    try:
        return fernet.decrypt(ciphertext[len(_FERNET_PREFIX) :].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError):
        logger.warning("运行配置密钥行 `%s` 无法解密：加密密钥可能已变更", key)
        return None


def _load_rows(db: Session | None) -> list[RuntimeConfig]:
    if db is not None:
        return list(db.scalars(select(RuntimeConfig)).all())
    try:
        from app.db.session import get_session_factory

        session = get_session_factory()()
        try:
            return list(session.scalars(select(RuntimeConfig)).all())
        finally:
            session.close()
    except Exception:  # noqa: BLE001 - 表尚未创建或数据库不可用时回退基础配置
        return []


def _build_effective(base: Settings, rows: list[RuntimeConfig]) -> Settings:
    overrides: dict[str, Any] = {}
    for row in rows:
        spec = SPEC_BY_KEY.get(row.key)
        if spec is None or spec.special:
            continue
        if spec.secret:
            if not row.secret_ciphertext:
                continue
            value = _decrypt_secret(row.secret_ciphertext, row.key)
            if value is None:
                continue
            overrides[row.key] = value
        else:
            overrides[row.key] = row.value_json
    if not overrides:
        return base
    data = base.model_dump()
    data.update(overrides)
    try:
        return Settings(**data)
    except (ValidationError, ValueError):
        logger.warning("运行配置存在非法值，已回退为环境变量基础配置；涉及键：%s", ", ".join(sorted(overrides)))
        return base


def get_effective_settings() -> Settings:
    """获取当前生效配置（数据库配置覆盖环境变量/默认值），按数据库地址与版本缓存。

    热路径无锁读取不可变缓存引用；未命中时在锁内单飞回源数据库（同版本仅一个线程查询，
    其余等待同一结果），避免配置失效瞬间多个请求同时全表读取 runtime_configs。
    """

    global _effective_cache
    base = get_settings()
    cached = _effective_cache
    if cached is not None and cached[0] == (base.database_url, _revision):
        return cached[1]
    with _cache_lock:
        cached = _effective_cache
        revision = _revision
        key = (base.database_url, revision)
        if cached is not None and cached[0] == key:
            return cached[1]
        rows = _load_rows(None)
        effective = _build_effective(base, rows)
        if _revision == revision:
            _effective_cache = (key, effective)
        return effective


def _is_env_set(base: Settings, field: str) -> bool:
    try:
        return field in base.model_fields_set
    except Exception:  # noqa: BLE001
        return False


def _validate_url(key: str, value: str, allowed_schemes: set[str], allow_empty: bool) -> str:
    text = value.strip()
    if not text:
        if allow_empty:
            return ""
        raise AppError(422, "validation_error", f"配置项 `{key}` 不能为空")
    if len(text) > 2000 or any(ord(ch) < 32 or ch.isspace() for ch in text) or "\\" in text:
        raise AppError(422, "validation_error", f"配置项 `{key}` 不是合法 URL")
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise AppError(422, "validation_error", f"配置项 `{key}` 不是合法 URL") from exc
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        expected = " / ".join(sorted(scheme + "://" for scheme in allowed_schemes))
        raise AppError(422, "validation_error", f"配置项 `{key}` 仅允许 {expected} 链接")
    if parsed.username or parsed.password:
        raise AppError(422, "validation_error", f"配置项 `{key}` 不允许包含认证信息")
    if key == "vote_explore_base_url":
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise AppError(422, "validation_error", "配置项 `vote_explore_base_url` 只能为站点源地址")
        return f"{parsed.scheme}://{parsed.netloc}"
    return text


def _validate_cors(value: str) -> str:
    if len(value) > 2000:
        raise AppError(422, "validation_error", "配置项 `cors_origins` 过长")
    if not value.strip():
        return ""
    cleaned: list[str] = []
    for item in value.split(","):
        origin = item.strip()
        if not origin:
            continue
        if origin == "*" or any(ord(ch) < 32 or ch.isspace() for ch in origin) or "\\" in origin:
            raise AppError(422, "validation_error", "配置项 `cors_origins` 含非法来源")
        try:
            parsed = urlsplit(origin)
        except ValueError as exc:
            raise AppError(422, "validation_error", "配置项 `cors_origins` 含非法来源") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise AppError(422, "validation_error", "配置项 `cors_origins` 含非法来源")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise AppError(422, "validation_error", "配置项 `cors_origins` 来源不应包含路径、查询或片段")
        normalized = f"{parsed.scheme}://{parsed.netloc}"
        if normalized not in cleaned:
            cleaned.append(normalized)
    return ",".join(cleaned)


def validate_value(spec: ConfigSpec, raw: Any) -> Any:
    """校验并归一化非密钥配置值；错误消息只包含键名，不回显输入值。"""

    key = spec.key
    if spec.kind == "bool":
        if not isinstance(raw, bool):
            raise AppError(422, "validation_error", f"配置项 `{key}` 必须为布尔值")
        return raw
    if spec.kind == "int":
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise AppError(422, "validation_error", f"配置项 `{key}` 必须为整数")
        bounds = _INT_RANGES.get(key)
        if bounds and not bounds[0] <= raw <= bounds[1]:
            raise AppError(422, "validation_error", f"配置项 `{key}` 超出允许范围")
        return raw
    if spec.kind == "float":
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise AppError(422, "validation_error", f"配置项 `{key}` 必须为数字")
        value = float(raw)
        bounds_f = _FLOAT_RANGES.get(key)
        if bounds_f and not bounds_f[0] <= value <= bounds_f[1]:
            raise AppError(422, "validation_error", f"配置项 `{key}` 超出允许范围")
        return value
    if not isinstance(raw, str):
        raise AppError(422, "validation_error", f"配置项 `{key}` 必须为字符串")
    value = raw.strip() if key != "app_name" else raw.strip()
    if len(value) > 2000:
        raise AppError(422, "validation_error", f"配置项 `{key}` 过长")
    if key in _URL_KEYS_OPTIONAL:
        return _validate_url(key, value, _URL_KEYS_OPTIONAL[key], allow_empty=True)
    if key in _URL_KEYS_REQUIRED:
        return _validate_url(key, value, _URL_KEYS_REQUIRED[key], allow_empty=False)
    if key == "cors_origins":
        return _validate_cors(value)
    if key == "contact_visibility":
        low = value.lower()
        if low not in {"hidden", "masked"}:
            raise AppError(422, "validation_error", "配置项 `contact_visibility` 仅允许 hidden 或 masked")
        return low
    if key == "vote_site_mode":
        low = value.lower()
        if low not in {"manual", "api", "auto", "disabled"}:
            raise AppError(422, "validation_error", "配置项 `vote_site_mode` 取值不合法")
        return low
    if key == "llm_provider":
        normalized = value.strip().lower().replace("-", "_")
        if normalized in {"openai_compatible", "openai", "deepseek", "compatible"}:
            return "openai_compatible"
        if normalized in {"disabled", "none", "off", "false"}:
            return "disabled"
        raise AppError(422, "validation_error", "配置项 `llm_provider` 仅允许 disabled 或 openai_compatible")
    if key == "crawl_suda_college_sites":
        return _validate_crawl_college_sites(value)
    if key == "vote_explore_submit_adapter":
        if value not in {"disabled", "generic_json"}:
            raise AppError(422, "validation_error", "配置项 `vote_explore_submit_adapter` 仅允许 disabled 或 generic_json")
        return value
    if key == "vote_explore_submit_path":
        return _validate_vote_submit_path(value)
    if key == "vote_explore_submit_id_field":
        if len(value) > 128 or not _VOTE_SUBMIT_ID_FIELD_RE.fullmatch(value):
            raise AppError(422, "validation_error", "配置项 `vote_explore_submit_id_field` 格式不合法")
        return value
    if key == "app_name":
        if not value or len(value) > 100:
            raise AppError(422, "validation_error", "配置项 `app_name` 长度不合法")
        return value
    return value


def _validate_vote_submit_path(value: str) -> str:
    """校验投稿转发相对路径：空值允许；非空必须为单个 `/` 开头且不含协议/查询/片段/空白。"""

    if value == "":
        return ""
    if len(value) > 300 or not value.startswith("/") or value.startswith("//"):
        raise AppError(422, "validation_error", "配置项 `vote_explore_submit_path` 必须为合法相对路径")
    if "://" in value or "//" in value or any(ch in value for ch in "?#\\") or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value
    ):
        raise AppError(422, "validation_error", "配置项 `vote_explore_submit_path` 必须为合法相对路径")
    if not _VOTE_SUBMIT_PATH_RE.fullmatch(value):
        raise AppError(422, "validation_error", "配置项 `vote_explore_submit_path` 必须为合法相对路径")
    return value


def _validate_crawl_college_sites(value: str) -> str:
    """校验苏大各学院官网入口 JSON 数组：仅允许 name 与 http/https url，禁止认证信息。"""

    if not value:
        return ""
    try:
        import json

        parsed = json.loads(value)
    except ValueError as exc:
        raise AppError(422, "validation_error", "配置项 `crawl_suda_college_sites` 必须为 JSON 数组") from exc
    if not isinstance(parsed, list) or len(parsed) > 100:
        raise AppError(422, "validation_error", "配置项 `crawl_suda_college_sites` 必须为 JSON 数组")
    cleaned: list[dict[str, str]] = []
    for item in parsed:
        if not isinstance(item, dict):
            raise AppError(422, "validation_error", "配置项 `crawl_suda_college_sites` 条目需为对象")
        url = _validate_url("crawl_suda_college_sites", str(item.get("url") or ""), {"http", "https"}, allow_empty=False)
        name = str(item.get("name") or "").strip()[:128]
        if not name:
            raise AppError(422, "validation_error", "配置项 `crawl_suda_college_sites` 条目缺少 name")
        cleaned.append({"name": name, "url": url})
    import json as _json

    return _json.dumps(cleaned, ensure_ascii=False)


def _validate_secret(spec: ConfigSpec, raw: Any) -> str:
    key = spec.key
    if not isinstance(raw, str):
        raise AppError(422, "validation_error", f"配置项 `{key}` 必须为字符串")
    if len(raw) > 8192:
        raise AppError(422, "validation_error", f"配置项 `{key}` 过长")
    if key == "jwt_secret" and len(raw) < 32:
        raise AppError(422, "validation_error", "配置项 `jwt_secret` 长度不能少于 32 位")
    if key == "admin_password" and len(raw) < 12:
        raise AppError(422, "validation_error", "管理员密码长度不能少于 12 位")
    if key in {"llm_api_key", "llm_balance_api_key", "feishu_app_secret", "feishu_user_access_token", "baoyanwang_password", "baoyanwang_cookie", "vote_site_api_token"} and raw != raw.strip():
        # 保留密码/令牌原样，但拒绝仅空白值
        if not raw.strip():
            raise AppError(422, "validation_error", f"配置项 `{key}` 不能为空白")
    return raw


def _configured_secret(rows: dict[str, RuntimeConfig], base: Settings, key: str, admin: AdminUser | None) -> bool:
    if key == "admin_password":
        return bool(admin is not None or (base.admin_password or "").strip())
    row = rows.get(key)
    if row is not None and row.secret_ciphertext:
        return True
    return bool(str(getattr(base, key, "") or "").strip())


def serialize_config(db: Session, admin: AdminUser | None = None) -> dict[str, Any]:
    """构造 GET/PUT 响应中的配置视图：密钥仅返回 configured/source，绝不返回明文或密文。"""

    base = get_settings()
    effective = get_effective_settings()
    rows = {row.key: row for row in db.scalars(select(RuntimeConfig)).all()}
    groups_out: list[dict[str, Any]] = []
    for group_id, group_label in GROUPS:
        if group_id == "feishu":
            # 飞书自动同步已下线：隐藏飞书配置分组，历史密文保留但不展示
            continue
        items: list[dict[str, Any]] = []
        for spec in _SPEC_LIST:
            if spec.group != group_id:
                continue
            row = rows.get(spec.key)
            if spec.special == "admin_username":
                value = admin.username if admin is not None else effective.admin_username
                configured = bool(value)
                source = "db" if admin is not None else ("env" if _is_env_set(base, "admin_username") else "default")
                items.append(
                    {
                        "key": spec.key,
                        "label": spec.label,
                        "type": spec.kind,
                        "secret": False,
                        "configured": configured,
                        "value": value,
                        "source": source,
                        "env_key": spec.key.upper(),
                        "writeable": True,
                        "restart_required": False,
                        "updated_at": _iso(admin.updated_at) if admin is not None else None,
                        "updated_by": admin.username if admin is not None else None,
                    }
                )
                continue
            if spec.special == "admin_password":
                configured = _configured_secret(rows, base, spec.key, admin)
                source = "db" if admin is not None else ("env" if (base.admin_password or "").strip() else "unset")
                items.append(
                    {
                        "key": spec.key,
                        "label": spec.label,
                        "type": spec.kind,
                        "secret": True,
                        "configured": configured,
                        "value": None,
                        "source": source,
                        "env_key": "ADMIN_PASSWORD",
                        "writeable": True,
                        "restart_required": False,
                        "updated_at": _iso(row.updated_at) if row else None,
                        "updated_by": row.updated_by_username if row else None,
                        "hint": "仅服务端使用；当前已配置" if configured else "仅服务端使用；当前未配置",
                    }
                )
                continue
            if spec.secret:
                configured = _configured_secret(rows, base, spec.key, admin)
                if row is not None and row.secret_ciphertext:
                    source = "db"
                elif configured:
                    source = "env"
                else:
                    source = "unset"
                items.append(
                    {
                        "key": spec.key,
                        "label": spec.label,
                        "type": spec.kind,
                        "secret": True,
                        "configured": configured,
                        "value": None,
                        "source": source,
                        "env_key": spec.key.upper(),
                        "writeable": spec.writeable,
                        "restart_required": spec.restart_required,
                        "updated_at": _iso(row.updated_at) if row else None,
                        "updated_by": row.updated_by_username if row else None,
                        "hint": "仅服务端使用；当前已配置" if configured else "仅服务端使用；当前未配置",
                    }
                )
                continue
            value = getattr(effective, spec.key)
            if row is not None:
                source = "db"
            elif _is_env_set(base, spec.key):
                source = "env"
            else:
                source = "default"
            configured = value is not None and value != ""
            items.append(
                {
                    "key": spec.key,
                    "label": spec.label,
                    "type": spec.kind,
                    "secret": False,
                    "configured": configured,
                    "value": value,
                    "source": source,
                    "env_key": spec.key.upper(),
                    "writeable": spec.writeable,
                    "restart_required": spec.restart_required,
                    "updated_at": _iso(row.updated_at) if row else None,
                    "updated_by": row.updated_by_username if row else None,
                }
            )
        if items:
            groups_out.append({"id": group_id, "label": group_label, "items": items})
    return {
        "groups": groups_out,
        "encryption": encryption_status(),
        "server_time": _utcnow().isoformat(),
    }


def secret_configured_count() -> int:
    """统计密钥类配置已配置数量（仅用于监控计数，不返回任何值）。"""

    base = get_settings()
    rows = {row.key: row for row in _load_rows(None)}
    count = 0
    for spec in _SPEC_LIST:
        if not spec.secret or spec.special:
            continue
        if spec.key == "jwt_secret" and _is_env_set(base, "jwt_secret") and (base.jwt_secret or "").strip():
            count += 1
        elif _configured_secret(rows, base, spec.key, None):
            count += 1
    return count


def _prepare_admin_changes(
    db: Session,
    admin: AdminUser,
    admin_payload: dict[str, Any] | None,
) -> tuple[str | None, str | None, dict[str, Any]]:
    """校验管理员用户名/密码变更，返回 (新用户名或 None, 新密码明文或 None, 附加信息)。"""

    if not admin_payload:
        return None, None, {}
    new_username: str | None = None
    new_password: str | None = None
    if "username" in admin_payload and admin_payload["username"] is not None:
        raw = admin_payload["username"]
        if not isinstance(raw, str):
            raise AppError(422, "validation_error", "管理员用户名必须为字符串")
        username = raw.strip()
        if not _ADMIN_USERNAME_RE.match(username):
            raise AppError(422, "validation_error", "管理员用户名需为 3-32 位字母、数字或下划线")
        if username != admin.username:
            exists = db.scalar(select(AdminUser).where(AdminUser.username == username))
            if exists is not None:
                raise AppError(409, "username_taken", "管理员用户名已存在")
            new_username = username
    if "password" in admin_payload and admin_payload["password"] is not None:
        raw_pwd = admin_payload["password"]
        if not isinstance(raw_pwd, str):
            raise AppError(422, "validation_error", "管理员密码必须为字符串")
        if len(raw_pwd) < 12 or len(raw_pwd) > 128:
            raise AppError(422, "validation_error", "管理员密码长度需为 12-128 位")
        new_password = raw_pwd
    return new_username, new_password, {}


def _reload_affected_services(changed_keys: set[str]) -> None:
    if any(key.startswith("sync_") for key in changed_keys):
        try:
            from app.services import sync_service

            sync_service.reload_scheduler_from_settings()
        except Exception:  # noqa: BLE001
            logger.warning("同步调度器重载失败，将在下次启动时使用新配置")


def update_config(
    db: Session,
    admin: AdminUser,
    *,
    values: dict[str, Any] | None = None,
    secrets: dict[str, Any] | None = None,
    clear: list[str] | None = None,
    admin_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """校验并写入运行配置；整请求先在内存完成校验与加密，再单事务提交。"""

    values = values or {}
    secrets = secrets or {}
    clear_list = list(clear or [])
    if not values and not secrets and not clear_list and not admin_payload:
        raise AppError(422, "validation_error", "至少需要提供一项配置修改")

    nonsecret_updates: dict[str, Any] = {}
    secret_updates_raw: dict[str, str] = {}
    cleared_keys: list[str] = []

    for key, raw in values.items():
        spec = SPEC_BY_KEY.get(str(key))
        if spec is None:
            raise AppError(422, "invalid_config_key", f"未知配置项 `{key}`")
        if spec.special:
            raise AppError(422, "invalid_config_key", f"配置项 `{key}` 请通过管理员账号字段写入")
        if not spec.writeable:
            raise AppError(422, "read_only_config_key", f"配置项 `{key}` 为只读配置")
        if spec.secret:
            raise AppError(422, "validation_error", f"配置项 `{key}` 属于密钥类，请使用 secrets 字段写入")
        if spec.group == "feishu":
            raise AppError(422, "feishu_config_retired", "飞书自动同步配置已下线，无需再设置飞书凭证或链接")
        nonsecret_updates[spec.key] = validate_value(spec, raw)

    for key, raw in secrets.items():
        spec = SPEC_BY_KEY.get(str(key))
        if spec is None:
            raise AppError(422, "invalid_config_key", f"未知配置项 `{key}`")
        if spec.special:
            raise AppError(422, "invalid_config_key", f"配置项 `{key}` 请通过管理员账号字段写入")
        if not spec.writeable:
            raise AppError(422, "read_only_config_key", f"配置项 `{key}` 为只读配置")
        if not spec.secret:
            raise AppError(422, "validation_error", f"配置项 `{key}` 不是密钥类，请使用 values 字段写入")
        if spec.group == "feishu":
            raise AppError(422, "feishu_config_retired", "飞书自动同步配置已下线，无需再设置飞书凭证或链接")
        if raw == "":
            continue
        secret_updates_raw[spec.key] = _validate_secret(spec, raw)

    for raw_key in clear_list:
        key = str(raw_key)
        spec = SPEC_BY_KEY.get(key)
        if spec is None:
            raise AppError(422, "invalid_config_key", f"未知配置项 `{key}`")
        if spec.special:
            raise AppError(422, "invalid_config_key", "管理员账号配置不可清除")
        if not spec.writeable:
            raise AppError(422, "read_only_config_key", f"配置项 `{key}` 为只读配置")
        if key in nonsecret_updates or key in secret_updates_raw:
            raise AppError(422, "validation_error", f"配置项 `{key}` 不能同时写入与清除")
        if spec.group == "feishu":
            raise AppError(422, "feishu_config_retired", "飞书自动同步配置已下线，历史飞书配置密文保留")
        if key not in cleared_keys:
            cleared_keys.append(key)

    new_username, new_password, _extra = _prepare_admin_changes(db, admin, admin_payload)
    if not nonsecret_updates and not secret_updates_raw and not cleared_keys and not new_username and not new_password:
        raise AppError(422, "validation_error", "没有可生效的配置修改")

    # 先确认加密能力，避免密钥配置不可用时产生部分写入
    encrypted_updates: dict[str, str] = {}
    if secret_updates_raw:
        fernet, _mode = _fernet_info()
        if fernet is None:
            raise AppError(503, "config_encryption_unavailable", "服务端加密密钥不可用，暂时无法保存密钥类配置")
        for key, raw_value in secret_updates_raw.items():
            encrypted_updates[key] = _encrypt_secret(raw_value)

    changed_keys: list[str] = []
    secret_keys: list[str] = []
    restart_keys: list[str] = []
    now = utcnow()
    rows = {row.key: row for row in db.scalars(select(RuntimeConfig)).all()}

    try:
        for key, value in nonsecret_updates.items():
            row = rows.get(key)
            if row is None:
                row = RuntimeConfig(key=key, is_secret=False)
                db.add(row)
            row.value_json = value
            row.secret_ciphertext = None
            row.is_secret = False
            row.updated_by_admin_id = admin.id
            row.updated_by_username = admin.username
            row.updated_at = now
            changed_keys.append(key)
        for key, cipher in encrypted_updates.items():
            row = rows.get(key)
            if row is None:
                row = RuntimeConfig(key=key, is_secret=True)
                db.add(row)
            row.value_json = None
            row.secret_ciphertext = cipher
            row.is_secret = True
            row.updated_by_admin_id = admin.id
            row.updated_by_username = admin.username
            row.updated_at = now
            changed_keys.append(key)
            secret_keys.append(key)
        for key in cleared_keys:
            row = rows.get(key)
            if row is not None:
                db.delete(row)
            if key not in changed_keys:
                changed_keys.append(key)

        if new_username:
            admin.username = new_username
            admin.updated_at = now
            changed_keys.append("admin_username")
        if new_password:
            from app.core.security import hash_password

            admin.password_hash = hash_password(new_password)
            admin.updated_at = now
            changed_keys.append("admin_password")

        for key in changed_keys:
            spec = SPEC_BY_KEY.get(key)
            if spec is not None and spec.restart_required and key not in restart_keys:
                restart_keys.append(key)

        if any(key in SPEC_BY_KEY and not SPEC_BY_KEY[key].special for key in changed_keys):
            from app.services import audit_service

            audit_service.write_audit(
                db,
                audit_service.ACTION_RUNTIME_CONFIG_UPDATE,
                actor_type="admin",
                actor_id=admin.id,
                actor_username=admin.username,
                target_type="runtime_config",
                detail={
                    "keys": [key for key in changed_keys if key not in {"admin_username", "admin_password"}],
                    "secret_keys": secret_keys,
                    "cleared": cleared_keys,
                    "restart_required_keys": restart_keys,
                },
            )
        if any(key in SPEC_BY_KEY and SPEC_BY_KEY[key].special for key in changed_keys):
            from app.services import audit_service

            if new_username:
                audit_service.write_audit(
                    db,
                    audit_service.ACTION_ADMIN_UPDATE_USERNAME,
                    actor_type="admin",
                    actor_id=admin.id,
                    actor_username=admin.username,
                    target_type="admin_user",
                    target_id=admin.id,
                    detail={"username": new_username},
                )
            if new_password:
                audit_service.write_audit(
                    db,
                    audit_service.ACTION_ADMIN_CHANGE_PASSWORD,
                    actor_type="admin",
                    actor_id=admin.id,
                    actor_username=admin.username,
                    target_type="admin_user",
                    target_id=admin.id,
                )
        db.commit()
    except AppError:
        db.rollback()
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("运行配置写入数据库失败：%s", type(exc).__name__)
        raise AppError(500, "config_write_failed", "配置保存失败，请稍后重试") from exc

    invalidate_runtime_cache()
    _reload_affected_services(set(changed_keys))
    try:
        db.refresh(admin)
    except Exception:  # noqa: BLE001
        pass

    warnings: list[str] = []
    if "jwt_secret" in changed_keys:
        warnings.append("JWT_SECRET 已更新：既有学生与管理员登录令牌将立即失效，请重新登录。")
    if restart_keys:
        warnings.append("以下配置需重启后端服务后生效：" + "、".join(restart_keys))
    if "sync_scheduler_enabled" in changed_keys or "sync_scheduler_poll_seconds" in changed_keys:
        warnings.append("同步调度配置已热重载。")

    return {
        "ok": True,
        "updated_keys": changed_keys,
        "cleared_keys": cleared_keys,
        "restart_required_keys": restart_keys,
        "warnings": warnings,
        "config": serialize_config(db, admin=admin),
    }
