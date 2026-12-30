"""导师真实职称（Title）判别与清洗工具。

背景：历史数据中自动抓取/附件整理流程会把 ``{学校}{姓名}导师公开信息`` 或
``导师公开信息（用户附件整理）`` 写入 ``title`` 字段，这属于来源说明文案而非真实职称。
本模块统一提供判别与清洗函数，供数据构建、公开接口序列化与评价回填复用，避免占位文案
被当作导师职称展示。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

_ZERO_WIDTH_RE = re.compile(r"[​‌‍﻿]")
_WHITESPACE_RE = re.compile(r"\s+")
_PUBLIC_INFO_RE = re.compile(r"^.{0,80}公开信息(?:[（(][^)）]*[)）])?$")

# 出现这些词时一定属于来源说明/抓取占位，而不是职称
_PLACEHOLDER_MARKERS = ("导师公开信息", "用户附件整理", "附件整理")
# 真实职称/职务/人才帽子常见语义（仅在文本包含“公开信息”时用于兜底判别）
_TITLE_KEYWORDS = (
    "教授", "副教授", "讲师", "助教", "研究员", "副研究员", "助理研究员",
    "博导", "博士生导师", "硕士生导师", "院士", "主任", "院长", "副院长", "书记",
    "处长", "部长", "校长", "所长", "副所长", "工程师", "实验师", "高级实验师",
    "博士后", "特聘", "长聘", "讲席", "杰青", "优青", "长江", "青年", "杰出",
    "荣誉", "顾问", "主席", "首席", "教师", "专家",
)


def _normalize(value: Any) -> str:
    """NFKC 归一全半角、去零宽字符并折叠连续空白。"""

    text = "" if value is None else str(value)
    text = unicodedata.normalize("NFKC", text)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = text.replace(" ", " ").replace("　", " ")
    return _WHITESPACE_RE.sub(" ", text).strip()


def is_real_mentor_title(value: Any, *, school: Any = None, name: Any = None) -> bool:
    """判断给定文本是否为导师真实职称/职务，而非抓取说明类占位文案。"""

    text = _normalize(value)
    if not text:
        return False
    compact = _WHITESPACE_RE.sub("", text)
    if any(marker in compact for marker in _PLACEHOLDER_MARKERS):
        return False
    if _PUBLIC_INFO_RE.match(compact):
        return False
    school_text = _WHITESPACE_RE.sub("", _normalize(school))
    name_text = _WHITESPACE_RE.sub("", _normalize(name))
    if school_text and name_text and compact == f"{school_text}{name_text}导师公开信息":
        return False
    if compact in {"导师公开信息", "公开信息", "暂无公开信息"}:
        return False
    if "公开信息" in compact:
        # 含公开信息且除校名/姓名/说明外没有职称语义的，视为来源说明
        remainder = compact.replace("公开信息", "")
        if school_text:
            remainder = remainder.replace(school_text, "")
        if name_text:
            remainder = remainder.replace(name_text, "")
        if not any(keyword in remainder for keyword in _TITLE_KEYWORDS):
            return False
        if len(compact) > 40:
            return False
    if len(compact) > 120:
        return False
    return True


def clean_mentor_title(value: Any, *, school: Any = None, name: Any = None) -> str | None:
    """清洗导师 title：真实职称保留规范化文本，占位说明/空值返回 ``None``。"""

    text = _normalize(value)
    if not is_real_mentor_title(text, school=school, name=name):
        return None
    return text
