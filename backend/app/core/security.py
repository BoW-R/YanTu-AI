"""密码哈希与 JWT 签发/校验（仅标准库实现）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any

from app.core.config import DEFAULT_JWT_SECRET
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError

logger = logging.getLogger("yantu.security")

# 学生用户名只要去除首尾空白后非空即可（最多 32 个字符），允许中文、英文、符号等可见字符；
# 仅排除换行/控制字符及零宽/双向控制字符，避免显示与日志注入。管理员用户名仍由独立 ASCII 规则约束。
USERNAME_RE = re.compile(r"^[^\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f]{1,32}$")
PBKDF2_ITERATIONS = 600_000
PBKDF2_MIN_ITERATIONS = 100_000
PBKDF2_MAX_ITERATIONS = 2_000_000
MAX_TOKEN_LENGTH = 4096

# 固定假哈希：用户不存在时仍执行一次等价 PBKDF2 计算，降低账号枚举的时序差异。
_DUMMY_PASSWORD_HASH = f"pbkdf2_sha256${PBKDF2_ITERATIONS}${'00' * 16}${'00' * 32}"

_EPHEMERAL_JWT_SECRET: str | None = None
_EPHEMERAL_LOCK = threading.Lock()


def hash_password(password: str) -> str:
    """使用 PBKDF2-HMAC-SHA256（600,000 次迭代、16 字节随机盐）生成密码哈希，返回 `pbkdf2_sha256$iterations$salt$digest`。"""

    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验明文密码与入库哈希是否匹配；格式异常或非 pbkdf2_sha256 时返回 False，比较使用 `hmac.compare_digest` 防时序攻击。"""

    try:
        scheme, iterations_raw, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iterations_raw)
        # 拒绝异常迭代次数，避免被篡改哈希触发 CPU 拒绝服务
        if not PBKDF2_MIN_ITERATIONS <= iterations <= PBKDF2_MAX_ITERATIONS:
            return False
        if len(salt_hex) < 32 or len(salt_hex) % 2 != 0 or len(digest_hex) != 64:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        if len(salt) < 16 or len(expected) != 32:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def verify_dummy_password(password: str) -> None:
    """对不存在用户执行一次与真实校验等价的 PBKDF2 计算（结果丢弃），用于缓解账号枚举时序差异。"""

    verify_password(password, _DUMMY_PASSWORD_HASH)


def _signing_secret() -> str:
    """获取 JWT 签名密钥：仅接受显式配置的强密钥；缺失、旧默认值或长度不足时生成进程级随机密钥并告警。"""

    global _EPHEMERAL_JWT_SECRET
    configured = (get_settings().jwt_secret or "").strip()
    if configured and configured != DEFAULT_JWT_SECRET and len(configured) >= 32:
        return configured
    with _EPHEMERAL_LOCK:
        if _EPHEMERAL_JWT_SECRET is None:
            _EPHEMERAL_JWT_SECRET = secrets.token_urlsafe(48)
            logger.critical(
                "JWT_SECRET 未配置、仍为旧默认值或长度不足 32 位：已启用进程级随机临时密钥（重启后旧登录态失效）；"
                "生产与多 worker 部署请通过 scripts/gen-secrets.sh 生成并持久化 JWT_SECRET"
            )
        return _EPHEMERAL_JWT_SECRET


def reset_ephemeral_secret() -> None:
    """清空进程级临时密钥（仅测试/配置重置时使用）。"""

    global _EPHEMERAL_JWT_SECRET
    with _EPHEMERAL_LOCK:
        _EPHEMERAL_JWT_SECRET = None


def _b64url_encode(data: bytes) -> str:
    """Base64URL 编码并去除尾部 `=` 填充（JWT 分段编码）。"""

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    """Base64URL 解码并自动补全 `=` 填充。"""

    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(user_id: str, username: str) -> str:
    """签发 HS256 JWT：payload 含 `sub=user_id`、`username`、`iat`、`exp=now+jwt_expire_days*86400`，

    使用 `JWT_SECRET` 作为 HMAC 密钥（不写入日志或响应）。
    """

    settings = get_settings()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "username": username,
        "aud": "student",
        "iat": now,
        "exp": now + settings.jwt_expire_days * 86400,
    }
    return _encode_jwt(payload)


def decode_access_token(token: str) -> dict[str, Any]:
    """校验并解析 JWT：验证签名、过期时间与 `sub`，任何异常统一抛出 401 `unauthorized`；不泄露具体失败原因。"""

    try:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise ValueError("invalid token length")
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("invalid token format")
        header_part, payload_part, signature_part = parts
        header = json.loads(_b64url_decode(header_part))
        if not isinstance(header, dict) or header.get("alg") != "HS256" or header.get("typ") != "JWT":
            raise ValueError("invalid header")
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        expected = hmac.new(_signing_secret().encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual = _b64url_decode(signature_part)
        if not hmac.compare_digest(expected, actual):
            raise ValueError("bad signature")
        payload = json.loads(_b64url_decode(payload_part))
        if not isinstance(payload, dict):
            raise ValueError("invalid payload")
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, int) or exp <= int(time.time()):
            raise ValueError("expired")
        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise ValueError("missing sub")
        return payload
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AppError(401, "unauthorized", "登录状态无效或已过期，请重新登录") from exc


def create_admin_access_token(admin_id: str, username: str, role: str = "admin") -> str:
    """签发管理员专用 HS256 JWT：scope 固定为 `admin`，有效期取 `ADMIN_TOKEN_EXPIRE_HOURS`（默认 12 小时）。

    与学生 token（无 scope 字段）共享签名密钥但通过 scope 隔离：学生 token 访问管理接口会被 `get_current_admin` 拒绝（403）。
    """

    settings = get_settings()
    now = int(time.time())
    expire_hours = settings.admin_token_expire_hours
    if not isinstance(expire_hours, int) or expire_hours <= 0:
        expire_hours = 12
    payload = {
        "sub": admin_id,
        "username": username,
        "role": role,
        "scope": "admin",
        "aud": "admin",
        "iat": now,
        "exp": now + expire_hours * 3600,
    }
    return _encode_jwt(payload)


def _encode_jwt(payload: dict[str, Any]) -> str:
    """使用 HS256 与当前签名密钥编码 JWT 字符串。"""

    header = {"alg": "HS256", "typ": "JWT"}
    header_part = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    signature = hmac.new(_signing_secret().encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_part}.{payload_part}.{_b64url_encode(signature)}"


def uses_default_secret() -> bool:
    """判断当前是否未配置安全强密钥（将使用进程级随机临时密钥），用于启动/健康检查提示，不返回密钥本身。"""

    configured = (get_settings().jwt_secret or "").strip()
    return not configured or configured == DEFAULT_JWT_SECRET or len(configured) < 32
