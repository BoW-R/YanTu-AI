"""结构化服务共用：构建提示词上下文并调用大模型适配层（自动降级）。"""
from __future__ import annotations

import re
from typing import Any

from app.llm.base import LLMMessage, LLMRequest, LLMResult
from app.llm.factory import complete_with_fallback
from app.prompt_builder import build_prompt_context


async def generate_narrative(
    *,
    mode: str,
    question: str,
    profile: dict[str, Any] | None,
    policy_entries: list[dict[str, Any]] | None = None,
    admission_entries: list[dict[str, Any]] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
) -> tuple[LLMResult, dict[str, Any]]:
    """结构化服务共用模型调用：先由 `build_prompt_context` 构建上下文，再把任务元数据（问题、档案、引用、检索结果、

    truncated_context 等）写入 LLMRequest.metadata，调用 `complete_with_fallback` 自动降级，返回 (LLMResult, ctx)。
    `timeout_seconds` / `max_retries` 仅覆盖本次请求，不改变全局配置。
    """

    ctx = build_prompt_context(
        profile,
        policy_entries or [],
        admission_entries or [],
        question,
        mode=mode,
        history=[],
    )
    metadata: dict[str, Any] = {
        "mode": mode,
        "service": mode,
        "question": question,
        "student_profile": profile,
        "citations": ctx["citations"],
        "retrieved_policy": ctx["context_variables"]["retrieved_policy"],
        "retrieved_admission_info": ctx["context_variables"]["retrieved_admission_info"],
        "truncated_context": ctx["truncated_context"],
    }
    if extra_metadata:
        metadata.update(extra_metadata)
    request = LLMRequest(
        messages=[LLMMessage(role=m["role"], content=m["content"]) for m in ctx["messages"]],
        metadata=metadata,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
    result = await complete_with_fallback(request)
    return result, ctx


def detect_school(text: str, loader) -> str | None:
    """从用户问题中识别知识库中出现的院校名称。"""
    if not text:
        return None
    names = getattr(loader, "school_names_sorted", None)
    if names is None:
        collected: set[str] = set()
        for dataset_key in ("universities", "camps", "mentors"):
            for item in loader.datasets[dataset_key]:
                school = getattr(item, "school", None)
                if school:
                    collected.add(school)
        names = sorted(collected, key=len, reverse=True)
    for name in names:
        if name and name in text:
            return name
    return None


def extract_email_sections(markdown: str) -> tuple[str | None, str | None]:
    """从模型输出中提取邮件主题与正文，兼容 Markdown 标题、加粗标签与纯文本称呼开头。"""

    text = (markdown or "").strip()
    if not text:
        return None, None
    # 去掉模型偶尔包裹整段输出的代码围栏。
    text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text).strip()

    subject: str | None = None
    subject_patterns = (
        r"^\s{0,3}#{1,4}\s*邮件主题\s*[：:]?\s*(.+?)\s*$",
        r"^\s*(?:\*\*)?邮件主题(?:\*\*)?\s*[：:]\s*(.+?)\s*$",
    )
    for pattern in subject_patterns:
        match = re.search(pattern, text, flags=re.MULTILINE)
        if match and match.group(1).strip().strip("*# "):
            subject = match.group(1).strip().strip("*# ").strip()
            break
    if not subject:
        match = re.search(r"^\s{0,3}#{1,4}\s*邮件主题\s*[：:]?\s*$\n+(.+?)\s*$", text, flags=re.MULTILINE)
        if match and match.group(1).strip().strip("*# "):
            subject = match.group(1).strip().strip("*# ").strip()

    body: str | None = None
    heading = re.search(r"^\s{0,3}#{1,4}\s*邮件正文[^\n]*\n+", text, flags=re.MULTILINE)
    if heading:
        rest = text[heading.end():]
        cut = re.search(r"^\s{0,3}#{1,4}\s+", rest, flags=re.MULTILINE)
        if cut:
            rest = rest[:cut.start()]
        body = rest.strip()
    if not body:
        match = re.search(
            r"^\s*(?:\*\*)?邮件正文(?:\*\*)?\s*[：:]\s*(.*)$",
            text,
            flags=re.MULTILINE | re.DOTALL,
        )
        if match:
            body = match.group(1).strip()
    if not body:
        # 没有显式“邮件正文”标记时，只要出现称呼行，也视为正文开始，避免模型格式差异导致整封邮件回退模板。
        lines = text.splitlines()
        start_index = next(
            (index for index, line in enumerate(lines) if re.match(r"^\s*(?:尊敬的|Dear\s)", line)),
            None,
        )
        if start_index is not None:
            body = "\n".join(lines[start_index:]).strip()
    if body:
        body = re.sub(r"^\s*#{1,6}\s*", "", body, flags=re.MULTILINE).strip()
        body = body.replace("**", "").replace("__", "").strip()
    return subject, body or None
