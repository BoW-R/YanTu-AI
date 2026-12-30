"""个人联系方式最小必要处理服务。

规则：
- 公开接口与运营控制台**永不返回联系方式原文**，只返回 `contact_masked` 与 `contact_present`；
- 默认 `CONTACT_VISIBILITY=hidden` 时公开响应不返回任何掩码内容，仅提示“联系方式默认不公开”；
- `masked` 策略下按手机号/邮箱/其他做最小必要掩码；
- 对备注、风评、摘要、正文等自由文本中的手机号、邮箱、微信/QQ 模式执行文本脱敏，防止通过备注绕过；
- 提供敏感信息检测函数，供定位求助发布前预览给出“请勿填写个人联系方式”的提醒。
"""
from __future__ import annotations

import re
from typing import Any

# 常见空值占位（归一化为 None）：中文“无/暂无/待补充”与英文简写
EMPTY_PLACEHOLDERS = {
    "",
    "无",
    "暂无",
    "待补充",
    "未知",
    "不详",
    "n/a",
    "na",
    "null",
    "none",
    "-",
    "--",
    "—",
    "/",
}

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_IM_RE = re.compile(r"(?i)((?:微信|wechat|wx|qq)\s*(?:号|号码)?\s*[:：]?\s*)([A-Za-z][A-Za-z0-9_-]{4,}|\d{5,12})")


def is_empty_value(value: Any) -> bool:
    """判断值是否应视为空值：None、纯空白或常见“无/暂无/待补充/N/A/-”占位。"""

    if value is None:
        return True
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    text = str(value).strip()
    return text.lower() in EMPTY_PLACEHOLDERS


def mask_phone(phone: str) -> str:
    """手机号最小必要掩码：保留前 3 位与后 4 位（如 138****1234）。"""

    return _PHONE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", phone)


def mask_email(email: str) -> str:
    """邮箱最小必要掩码：仅保留本地部分首字符与域名（如 a***@example.com）。"""

    return _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", email)


def mask_text(text: str | None) -> str | None:
    """对自由文本做联系方式脱敏：手机号、邮箱、带标签的微信/QQ 号统一打码。"""

    if text is None:
        return None
    raw = str(text)
    # 无敏感字符时快速短路，避免对普通文本执行三次正则扫描
    if "@" not in raw and not any(ch.isdigit() for ch in raw) and not any(
        marker in raw.lower() for marker in ("微信", "wechat", "wx", "qq")
    ):
        return raw
    result = mask_phone(raw)
    result = mask_email(result)
    result = _IM_RE.sub(lambda m: f"{m.group(1)}***", result)
    return result


def mask_contact(value: str | None) -> str | None:
    """按最小必要原则掩码整条联系方式字段：优先识别手机号/邮箱，否则仅保留前 2 个字符。"""

    if is_empty_value(value):
        return None
    raw = str(value).strip()
    if _PHONE_RE.search(raw):
        return mask_phone(raw)
    if _EMAIL_RE.search(raw):
        return mask_email(raw)
    visible = raw[:2] if len(raw) > 2 else raw[:1]
    return f"{visible}***"


def public_contact_fields(contact_info: str | None, visibility: str) -> dict[str, Any]:
    """构造面向公开/管理接口的联系方式字段（绝不包含原文）。

    参数：`contact_info` 数据库中的原始联系方式；`visibility` 为 `hidden` 或 `masked`。
    返回：`{contact_masked, contact_hidden, contact_present, contact_note}`。
    """

    present = not is_empty_value(contact_info)
    if not present:
        return {
            "contact_masked": None,
            "contact_hidden": True,
            "contact_present": False,
            "contact_note": "联系方式信息暂缺",
        }
    if visibility == "masked":
        return {
            "contact_masked": mask_contact(contact_info),
            "contact_hidden": False,
            "contact_present": True,
            "contact_note": "联系方式已按最小必要原则掩码展示",
        }
    return {
        "contact_masked": None,
        "contact_hidden": True,
        "contact_present": True,
        "contact_note": "联系方式默认不公开，如需联系请在授权范围内人工核实",
    }


def contains_sensitive(text: str | None) -> list[str]:
    """检测文本中是否包含手机号/邮箱/微信/QQ 等联系方式模式，返回命中类型列表（用于发布前提醒）。"""

    if not text:
        return []
    found: list[str] = []
    if _PHONE_RE.search(text):
        found.append("疑似手机号")
    if _EMAIL_RE.search(text):
        found.append("疑似邮箱")
    if _IM_RE.search(text):
        found.append("疑似微信/QQ 号")
    return found
