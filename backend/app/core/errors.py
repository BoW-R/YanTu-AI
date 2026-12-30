"""统一错误类型与响应格式。"""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    """业务统一异常：携带 HTTP 状态码、机器可读错误码、中文消息与可选详情，由 `main.py` 统一转换为错误响应。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """初始化业务异常。


        参数：`status_code` HTTP 状态码；`code` 错误码（如 unauthorized/validation_error/not_found）；
        `message` 面向用户的中文消息；`details` 可选附加信息（默认空字典）。
        """

        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """构造统一错误响应体 `{error: {code, message, details}}`。"""

    return {"error": {"code": code, "message": message, "details": details or {}}}
