"""AI 输出后处理：概率数字替换、学生端可信度标记清理与引用回填。"""
from __future__ import annotations

import re
from typing import Any

_PROBABILITY_PATTERNS = [
    re.compile(r"(?:录取概率|录取几率|上岸概率|申请成功率|录取可能性)[^\n。；;]{0,12}?\d{1,3}(?:\.\d+)?\s*%"),
    re.compile(r"\d{1,3}(?:\.\d+)?\s*%\s*(?:的)?(?:录取概率|录取几率|上岸概率|成功率)"),
]

_STUDENT_MARKERS = (
    "【官方已核验】",
    "【历史数据，仅供参考】",
    "【待核验】",
    "【AI分析建议】",
    "【信息暂缺】",
    "（非当年，历史参考）",
)
_STUDENT_LABEL_TERMS = (
    r"官方已核验",
    r"历史数据[，,]\s*仅供参考",
    r"AI\s*分析建议",
    r"待核验",
    r"历史参考",
    r"信息暂缺",
)
_BRACKETED_LABEL_RE = re.compile(
    r"[（(\[【]\s*(?:" + "|".join(_STUDENT_LABEL_TERMS) + r"|非当年[，,]\s*历史参考)\s*[）)\]】]"
)
_BARE_LABEL_RE = re.compile(r"(?:" + "|".join(_STUDENT_LABEL_TERMS) + r")")
_EMPTY_BRACKETS_RE = re.compile(r"[（(]\s*[）)]|【\s*】")


def strip_student_markers(text: str) -> str:
    """清除学生端不应出现的可信度标记（方括号、括号与裸标签）及历史参考后缀。"""
    cleaned = text or ""
    for marker in _STUDENT_MARKERS:
        cleaned = cleaned.replace(marker, "")
    cleaned = _BRACKETED_LABEL_RE.sub("", cleaned)
    cleaned = _BARE_LABEL_RE.sub("", cleaned)
    cleaned = _EMPTY_BRACKETS_RE.sub("", cleaned)
    cleaned = re.sub(r"(?m)^[ \t]*[：:、，,]\s*", "", cleaned)
    cleaned = re.sub(r"([，,、])[ \t]*[，,、]+", r"\1", cleaned)
    cleaned = re.sub(r"([。；;！？!?])[ \t]*[，,、]+", r"\1", cleaned)
    cleaned = re.sub(r"[，,、][ \t]*([。；;！？!?])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned


def strip_probability_claims(text: str) -> tuple[str, bool]:
    """将模型输出中的精确录取概率百分比表述替换为定性说明，返回 (新文本, 是否调整)。"""

    if not text:
        return text, False
    adjusted = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal adjusted
        adjusted = True
        return "定性判断：录取可能性需结合当年招生计划与竞争者情况综合评估（不提供精确百分比）"

    for pattern in _PROBABILITY_PATTERNS:
        text = pattern.sub(_replace, text)
    return text, adjusted


def adjust_credibility_markers(text: str, citations: list[dict[str, Any]]) -> tuple[str, bool]:
    """清理模型输出中的学生端可信度标记残留，保持函数签名兼容。"""
    cleaned = strip_student_markers(text)
    return cleaned, cleaned != text


def citations_markdown(citations: list[dict[str, Any]]) -> str:
    """生成 Markdown 数据来源列表；无引用时说明暂未收录相关信息。"""

    if not citations:
        return "### 数据来源\n- 暂无命中来源，相关信息暂未收录。"
    lines = ["### 数据来源"]
    for citation in citations:
        year = citation.get("year") if citation.get("year") is not None else "未标注"
        source = citation.get("source") or {}
        name = source.get("name") or "来源未注明"
        url = source.get("url")
        source_text = f"[{name}]({url})" if url else name
        line = f"- {citation.get('title') or '未命名条目'}｜适用年份：{year}｜来源：{source_text}"
        lines.append(line)
    return "\n".join(lines)


def append_citations_section(text: str, citations: list[dict[str, Any]]) -> str:
    """在正文末尾追加统一的“数据来源”章节；已包含该章节时不重复追加。"""

    body = (text or "").rstrip()
    if "### 数据来源" in body:
        return body
    return f"{body}\n\n---\n{citations_markdown(citations)}"


def postprocess_ai_content(
    content: str, citations: list[dict[str, Any]]
) -> tuple[str, dict[str, bool]]:
    """AI 输出后处理总入口：依次执行概率表述替换、可信度标记清理与引用章节回填，返回文本与调整标记。"""

    text = content or ""
    text, probability_adjusted = strip_probability_claims(text)
    text, credibility_adjusted = adjust_credibility_markers(text, citations)
    text = append_citations_section(text, citations)
    return text, {
        "probability_adjusted": probability_adjusted,
        "credibility_adjusted": credibility_adjusted,
    }
