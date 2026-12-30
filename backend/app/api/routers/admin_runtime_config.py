"""运营控制台运行配置接口（前缀 `/api/admin/runtime-config`，全部要求管理员 JWT）。

安全约定：仅返回配置元数据与“是否已配置/来源”；密钥类配置值恒为 null，不回显明文或密文，
不写入日志与审计明文，错误消息不回显提交值。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin, DbSession
from app.services import runtime_config_service

router = APIRouter(prefix="/admin/runtime-config", tags=["admin-runtime-config"])


class AdminAccountInput(BaseModel):
    """管理员账号写入块：用户名与密码（密码仅在内存哈希后更新账号，不进入配置表）。"""

    username: str | None = None
    password: str | None = None


class RuntimeConfigUpdateInput(BaseModel):
    """运行配置写入请求：非敏感 values、密钥 secrets、清除清单 clear 与管理员账号块 admin。"""

    values: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Any] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)
    admin: AdminAccountInput | None = None


@router.get("")
def get_runtime_config(admin: CurrentAdmin, db: DbSession):
    """读取运行配置 `GET /api/admin/runtime-config`。"""

    return runtime_config_service.serialize_config(db, admin=admin)


@router.put("")
def put_runtime_config(payload: RuntimeConfigUpdateInput, admin: CurrentAdmin, db: DbSession):
    """写入运行配置 `PUT /api/admin/runtime-config`：校验后单事务保存并写脱敏审计。"""

    return runtime_config_service.update_config(
        db,
        admin,
        values=payload.values,
        secrets=payload.secrets,
        clear=payload.clear,
        admin_payload=payload.admin.model_dump() if payload.admin is not None else None,
    )
