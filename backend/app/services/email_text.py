"""套磁邮件文本整理：清理档案字段中的小标题、项目符号与过长细节，供本地模板与模型上下文复用。"""
from __future__ import annotations

import re
from typing import Any

# 常见档案字段/简历小标题：这些标签只用于后台录入，不应原样出现在套磁邮件里。
_FIELD_HEADING_RE = re.compile(
    r"(?:^|[\s；;。])"
    r"(?:我的)?"
    r"(?:职责与贡献|主要职责|职责与贡献|工作内容|主要工作|项目内容|项目介绍|项目描述|个人贡献|贡献|科研经历|项目经历|工作成果|主要成果)"
    r"\s*[：:]\s*"
)
_BULLET_RE = re.compile(r"^\s*(?:[-*•·●○▪]|\(?\d+[.、)\)]|[①②③④⑤⑥⑦⑧⑨⑩])\s*")
_SUBLABEL_RE = re.compile(r"^([^：:，,。；;]{2,14})[：:]\s*(.+)$")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+|\.\s+")
_LEADING_INTEREST_LABEL_RE = re.compile(
    r"^\s*(?:主要)?(?:研究)?(?:方向|领域|兴趣|研究兴趣)"
    r"(?:主要包括|包括|主要为|为|是|有)?\s*[：:]?\s*"
)
_INTEREST_SPLIT_RE = re.compile(r"[、，,；;/|]+")


def normalize_mentor_interests(interests: list[Any] | None, *, limit: int = 6) -> list[str]:
    """把导师研究方向整理为短词列表，去掉“主要研究方向包括”等前缀和标点。"""

    normalized: list[str] = []
    for raw in interests or []:
        text = str(raw or "").strip()
        if not text:
            continue
        text = _LEADING_INTEREST_LABEL_RE.sub("", text).strip("。；; ")
        if not text:
            continue
        parts = [part.strip("。；; ") for part in _INTEREST_SPLIT_RE.split(text) if part.strip("。；; ")]
        if len(parts) <= 1:
            parts = [text]
        for part in parts:
            part = re.sub(r"(?:等(?:相关)?(?:方向|领域)?)$", "", part).strip()
            if not part or len(part) > 50:
                continue
            if part not in normalized:
                normalized.append(part)
            if len(normalized) >= limit:
                return normalized
    return normalized


def mentor_interest_terms(interests: list[Any] | None) -> list[str]:
    """将导师方向拆成用于项目相关度排序的短词（中文二元组与英文词）。"""

    terms: list[str] = []
    for item in normalize_mentor_interests(interests, limit=10):
        text = item.lower()
        terms.append(text)
        for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
            terms.extend(run[index:index + 2] for index in range(max(0, len(run) - 1)))
        terms.extend(re.findall(r"[a-z][a-z0-9+#.-]{1,}", text))
    return list(dict.fromkeys(terms))



def tidy_email_body(text: str) -> str:
    """清理模型正文中可能残留的档案字段标题和列表符号，保留正常段落。"""

    if not text:
        return ""
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("以下内容基于本地知识库与规则整理。\n\n", "")
    cleaned = cleaned.replace("以下内容基于本地知识库与规则整理。", "")
    lines = cleaned.split("\n")
    output: list[str] = []
    bullet_buffer: list[str] = []

    def flush_bullets() -> None:
        if not bullet_buffer:
            return
        joined = "；".join(item.strip("；;。 ") for item in bullet_buffer if item.strip("；;。 "))
        if joined:
            output.append(joined + "。")
        bullet_buffer.clear()

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_bullets()
            if output and output[-1] != "":
                output.append("")
            continue
        # Markdown 加粗/标题只是模型格式，不应出现在纯文本邮件正文里。
        stripped = stripped.replace("**", "").replace("__", "").strip()
        if stripped.startswith("#"):
            stripped = stripped.lstrip("#").strip()
        # 档案字段名不应作为邮件小标题出现。
        if re.fullmatch(
            r"(?:我的)?(?:职责与贡献|主要职责|职责与贡献|工作内容|主要工作|项目介绍|项目描述|个人贡献|贡献|科研经历|项目经历)\s*[:：]?\s*",
            stripped,
        ):
            continue
        if _BULLET_RE.match(stripped):
            item = _BULLET_RE.sub("", stripped).strip()
            item = _FIELD_HEADING_RE.sub("", item).strip()
            match = _SUBLABEL_RE.match(item)
            if match and not re.search(r"\d{4}|https?|www\.", match.group(1), flags=re.IGNORECASE):
                item = match.group(2).strip()
            if item:
                bullet_buffer.append(item)
            continue
        flush_bullets()
        line = _FIELD_HEADING_RE.sub("", stripped).strip()
        match = _SUBLABEL_RE.match(line)
        if match and not re.search(r"\d{4}|https?|www\.", match.group(1), flags=re.IGNORECASE):
            line = match.group(2).strip()
        if line:
            output.append(line)
    flush_bullets()
    result = "\n".join(output).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    result = re.sub(r"。。+", "。", result)
    result = re.sub(r"。\s*；", "。", result)
    result = re.sub(r"；\s*。", "。", result)
    return result


def _strip_line_noise(text: str) -> list[str]:
    lines: list[str] = []
    for raw_line in re.split(r"[\r\n]+", text or ""):
        line = raw_line.strip()
        if not line:
            continue
        line = _FIELD_HEADING_RE.sub("", line).strip()
        line = _BULLET_RE.sub("", line).strip()
        match = _SUBLABEL_RE.match(line)
        if match:
            label = match.group(1).strip()
            # 去掉“多视图增强：”“前端开发：”这类短小标题；不误伤年份、网址等真实内容。
            if not re.search(r"\d{4}|https?|www\.", label, flags=re.IGNORECASE):
                line = match.group(2).strip()
        line = _BULLET_RE.sub("", line).strip()
        if line:
            lines.append(line)
    return lines


def condense_email_text(value: Any, *, limit: int = 120) -> str:
    """把档案长文压缩为可直接改写的短句，移除字段标签、项目符号和过长细节。

    返回值不带结尾标点；调用方负责拼接成完整句子。
    """

    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = _FIELD_HEADING_RE.sub("", raw)
    lines = _strip_line_noise(raw)
    if not lines:
        return ""
    joined = "。".join(lines)
    sentences: list[str] = []
    for piece in _SENTENCE_SPLIT_RE.split(joined):
        sentence = piece.strip(" ，,；;。.")
        if len(sentence) < 4:
            continue
        sentences.append(sentence)
    if not sentences:
        return ""
    picked: list[str] = []
    total = 0
    for sentence in sentences:
        if picked and total + len(sentence) > limit:
            break
        if not picked and len(sentence) > limit:
            sentence = sentence[:limit].rstrip("，,、；; ")
            picked.append(sentence)
            break
        picked.append(sentence)
        total += len(sentence)
    if not picked:
        return ""
    return "；".join(picked)
