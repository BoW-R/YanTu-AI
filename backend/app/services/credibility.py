"""信息可信度枚举、中文标记与排序优先级。前后端保持同一映射。

五类标记贯穿数据文件、知识接口、服务响应与前端展示；前端 `CREDIBILITY_LABELS` 必须与本模块保持一致。
"""
from __future__ import annotations

from enum import Enum
from typing import Any


class Credibility(str, Enum):
    """五类可信度枚举：official_verified / historical_reference / pending_verification / ai_suggestion / missing_info。"""

    OFFICIAL_VERIFIED = "official_verified"
    HISTORICAL_REFERENCE = "historical_reference"
    PENDING_VERIFICATION = "pending_verification"
    AI_SUGGESTION = "ai_suggestion"
    MISSING_INFO = "missing_info"


CREDIBILITY_LABELS: dict[str, str] = {
    Credibility.OFFICIAL_VERIFIED.value: "【官方已核验】",
    Credibility.HISTORICAL_REFERENCE.value: "【历史数据，仅供参考】",
    Credibility.PENDING_VERIFICATION.value: "【待核验】",
    Credibility.AI_SUGGESTION.value: "【AI分析建议】",
    Credibility.MISSING_INFO.value: "【信息暂缺】",
}

# 数值越小越可信，用于检索与裁剪排序
CREDIBILITY_PRIORITY: dict[str, int] = {
    Credibility.OFFICIAL_VERIFIED.value: 0,
    Credibility.PENDING_VERIFICATION.value: 1,
    Credibility.HISTORICAL_REFERENCE.value: 2,
    Credibility.AI_SUGGESTION.value: 3,
    Credibility.MISSING_INFO.value: 4,
}

CREDIBILITY_CATEGORY_LABELS: dict[str, str] = {
    "policy": "苏大推免政策",
    "university": "院校招生信息",
    "camp": "夏令营/预推免通知",
    "mentor": "导师公开信息",
    "ai": "AI 分析",
}

VALID_CREDIBILITIES = set(CREDIBILITY_LABELS.keys())


def is_valid(value: str) -> bool:
    """判断字符串是否为合法可信度枚举值。"""

    return value in VALID_CREDIBILITIES


def label_for(value: str) -> str:
    """将可信度代码映射为中文标记；未知值抛出 ValueError 以防止非法标记落入响应。"""

    if value not in CREDIBILITY_LABELS:
        raise ValueError(f"未知的可信度标记: {value}")
    return CREDIBILITY_LABELS[value]


def credibility_rank(value: str) -> int:
    """返回可信度排序优先级（数值越小越可信），未知值记 99。"""

    return CREDIBILITY_PRIORITY.get(value, 99)


def citation_from_item(item: dict[str, Any], category: str | None = None) -> dict[str, Any]:
    """把知识条目 / 检索结果统一成引用结构。"""
    credibility = item.get("credibility", Credibility.PENDING_VERIFICATION.value)
    source = item.get("source") or {}
    data = item.get("data") or {}
    return {
        "data_id": item.get("id"),
        "title": item.get("title"),
        "category": category or item.get("category") or "policy",
        "year": item.get("applicable_year"),
        "source": {"name": source.get("name", ""), "url": source.get("url")},
        "credibility": credibility,
        "credibility_label": label_for(credibility),
        "confidence_note": item.get("confidence_note") or data.get("confidence_note") or "",
    }


def flags_from_citations(citations: list[dict[str, Any]], extra: list[str] | None = None) -> list[str]:
    """从引用列表与额外标记中提取去重后的 credibility_flags 列表（保持出现顺序）。"""

    flags: list[str] = []
    for citation in citations:
        c = citation.get("credibility")
        if c and c not in flags:
            flags.append(c)
    for item in extra or []:
        if item not in flags:
            flags.append(item)
    return flags
