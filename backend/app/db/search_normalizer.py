"""检索/过滤归一化纯函数：知识条目检索文本、精选链接归一字段与风评文本归一。

本模块不依赖 ORM 模型，供 `db/session.py` 启动回填、`db/models.py` 会话事件与各服务层共同调用，
确保 SQL 下推使用的影子列与既有 Python 过滤逻辑逐字符一致（Python 3.11 兼容）。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

_ZERO_WIDTH_RE = re.compile(r"[​‌‍﻿]")


def entry_search_haystack(row: Any) -> str:
    """构造知识条目公开关键词检索文本（小写），与既有公开接口字段集合保持一致。"""

    directions = getattr(row, "research_directions", None) or []
    return " ".join(
        [
            getattr(row, "title", None) or "",
            getattr(row, "summary", None) or "",
            getattr(row, "content", None) or "",
            getattr(row, "school", None) or "",
            getattr(row, "college", None) or "",
            getattr(row, "teacher", None) or "",
            " ".join(str(item) for item in directions),
            getattr(row, "assessment_result", None) or "",
            getattr(row, "notes", None) or "",
            getattr(row, "reputation", None) or "",
            getattr(row, "discovery_channel", None) or "",
            getattr(row, "source_name", None) or "",
        ]
    ).lower()


def normalize_text(value: Any) -> str:
    """去掉全部空白、统一全角/窄字符并转小写，用于姓名与学院的宽松比较。"""

    text = "" if value is None else str(value)
    text = text.replace("　", " ").replace("\xa0", " ")
    text = text.replace("（", "(").replace("）", ")").replace("／", "/")
    text = re.sub(r"\s+", "", text)
    return text.lower()


def normalize_name(value: Any) -> str:
    """归一导师姓名：仅去空白与统一大小写，不擅自扩展“老师/教授”等称谓。"""

    return normalize_text(value)


def normalize_college(value: Any) -> str:
    """归一学院名称：去空白、统一括号与斜杠宽度。"""

    return normalize_text(value)


def normalize_review_text(value: Any) -> str:
    """风评内容归一化键：NFKC、去零宽/NBSP、空白折叠、去首尾空白并忽略大小写。"""

    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = _ZERO_WIDTH_RE.sub("", text)
    text = text.replace("\xa0", " ").replace("　", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text.casefold()


def curated_search_haystack(row: Any) -> str:
    """精选链接/评价关键词检索文本（归一化），与既有列表过滤字段集合逐字符一致。"""

    tags = getattr(row, "tags", None) or []
    raw_payload = getattr(row, "review_payload", None)
    joined = " ".join(
        [
            getattr(row, "title", None) or "",
            getattr(row, "url", None) or "",
            getattr(row, "source_name", None) or "",
            getattr(row, "source_note", None) or "",
            getattr(row, "note", None) or "",
            getattr(row, "school", None) or "",
            getattr(row, "college", None) or "",
            getattr(row, "teacher", None) or "",
            getattr(row, "direction", None) or "",
            getattr(row, "homepage_url", None) or "",
            getattr(row, "public_contact", None) or "",
            " ".join(str(tag) for tag in tags),
            str(raw_payload or ""),
        ]
    )
    return normalize_review_text(joined)


def curated_shadow_values(row: Any) -> dict[str, str]:
    """计算 CuratedLink 的归一化过滤影子列值（与公开列表过滤语义一致）。"""

    tags = getattr(row, "tags", None) or []
    return {
        "school_norm": normalize_college(getattr(row, "school", None)),
        "college_norm": normalize_college(getattr(row, "college", None)),
        "teacher_norm": normalize_text(getattr(row, "teacher", None)),
        "direction_norm": normalize_text(getattr(row, "direction", None)),
        "tags_norm": "\x1f".join(normalize_review_text(tag) for tag in tags),
        "search_haystack": curated_search_haystack(row),
    }


TAG_DELIMITER = "\x1f"
