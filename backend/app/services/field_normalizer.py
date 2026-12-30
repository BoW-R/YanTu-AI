"""知识库字段归一化服务：将飞书多维表格记录与文档内容归一为统一条目结构。

覆盖字段（与 DESIGN.md 3.4.2 一致）：
学校、学院、老师、研究方向、考核结果、联系方式、备注、风评、了解途径、适用年份、更新时间，以及来源链接、
来源名称、同步时间、可信度、置信说明、标签、未知字段与缺失字段。

容错原则：
- 空值（None/空串/“无/暂无/待补充/N/A/-”等）统一归一为 None 并记入 `missing_fields`，不抛错；
- 列名按别名表做完整字段名匹配（先精确、后宽松），避免“学校/学院”子串误配；
- 明显字段错位（如“学校”列出现“学院”语义）不做高置信猜测：原值保留到 `extra_fields`，标准字段置空并记为异常；
- 未知列保留到 `extra_fields`（字符串经联系方式脱敏），不丢弃；
- 缺少 record_id 时用内容哈希生成稳定 `external_id`；整条非对象记录由调用方跳过并计数。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from app.services import contact_service
from app.services.credibility import VALID_CREDIBILITIES

# 标准字段 -> 列名别名表；列名归一后按“完整字段名”匹配（先精确匹配，再做明确别名匹配）
FIELD_ALIASES: dict[str, set[str]] = {
    "school": {"学校", "院校", "高校", "大学", "school", "university", "学校名称", "本科学校", "院校名称"},
    "college": {"学院", "院系", "院", "系", "所在学院", "college", "faculty", "school_of", "学院名称", "院系名称"},
    "teacher": {"老师", "导师", "教师", "姓名", "导师姓名", "teacher", "mentor", "name", "老师姓名"},
    "research_directions": {
        "研究方向",
        "方向",
        "研究兴趣",
        "研究领域",
        "direction",
        "research_directions",
        "research_interests",
        "研究方向/领域",
    },
    "assessment_result": {
        "考核结果",
        "考核",
        "结果",
        "录取结果",
        "offer",
        "assessment",
        "result",
        "考核情况",
        "最终结果",
    },
    "contact_info": {"联系方式", "联系", "邮箱", "电话", "微信", "qq", "contact", "email", "phone", "联系邮箱", "联系电话"},
    "notes": {"备注", "说明", "补充", "note", "notes", "remark", "remarks", "补充说明"},
    "reputation": {"风评", "评价", "口碑", "学生评价", "reputation", "review", "评论区", "风评/评价"},
    "discovery_channel": {"了解途径", "途径", "渠道", "如何了解", "channel", "source_channel", "信息来源途径"},
    "applicable_year": {"适用年份", "年份", "year", "适用年度"},
    "source_updated_at": {"更新时间", "更新日期", "发布日期", "updated_at", "updated_date", "update_time"},
}

# 标准字段中文名（用于生成缺失字段提示与标题）
FIELD_LABELS: dict[str, str] = {
    "school": "学校",
    "college": "学院",
    "teacher": "老师",
    "research_directions": "研究方向",
    "assessment_result": "考核结果",
    "contact_info": "联系方式",
    "notes": "备注",
    "reputation": "风评",
    "discovery_channel": "了解途径",
    "source_updated_at": "更新时间",
}

# 归一化后认为可展示的核心字段（用于 missing_fields 与信息暂缺标记）
_NORMALIZED_FIELDS = list(FIELD_LABELS.keys())
_ZERO_WIDTH_RE = re.compile(r"[​-‏‪-‮﻿]")
_PUNCT_RE = re.compile(r"[\s　:：/\\()（）\[\]【】<>《》'\"“”‘’·,，.。;；_-]+")
_YEAR_RE = re.compile(r"(20\d{2}|19\d{2})")


def normalize_header(name: Any) -> str:
    """归一列名：去除零宽字符与全角空格、统一小写并去除常见标点，用于别名匹配。"""

    text = _ZERO_WIDTH_RE.sub("", str(name or "")).strip().lower()
    return _PUNCT_RE.sub("", text)


# 预计算别名归一表：{"归一列名": 标准字段}
_ALIAS_LOOKUP: dict[str, str] = {}
for _canonical, _aliases in FIELD_ALIASES.items():
    for _alias in _aliases:
        _ALIAS_LOOKUP[normalize_header(_alias)] = _canonical


def match_field(column_name: Any) -> str | None:
    """根据列名返回标准字段名；未匹配返回 None。

    仅做完整字段名匹配（如“学院”不会匹配“学校”），避免包含关系造成字段错位。
    """

    return _ALIAS_LOOKUP.get(normalize_header(column_name))


def extract_text(value: Any) -> str | None:
    """将飞书字段值归一为字符串（尽力而为，任何类型都不抛错）。

    支持：文本分段数组（`[{type:"text", text:"..."}]`）、多选/单选数组、人员字段（取 name 不取手机号/open_id）、
    链接字段（优先 text 其次 link）、数字/布尔、日期毫秒时间戳（转 YYYY-MM-DD）；未知对象降级为 JSON 文本。
    """

    if value is None:
        return None
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        # 13 位毫秒时间戳按 UTC 日期展示，其余按数字字符串
        if float(value).is_integer() and int(value) > 10_000_000_000:
            try:
                return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            except (OverflowError, OSError, ValueError):
                return str(value)
        return str(int(value)) if float(value).is_integer() else str(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        # 链接字段 / 飞书富文本段 / 人员对象
        for key in ("text", "name", "link", "value", "title"):
            if key in value and value[key] not in (None, ""):
                return extract_text(value[key])
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        if not value:
            return None
        # 飞书文本/富文本字段：分段数组直接拼接（如 [{type:"text",text:"南京"},{type:"text",text:"大学"}] -> "南京大学"）
        if all(isinstance(item, dict) and ("type" in item or "text" in item or "link" in item) for item in value):
            joined_text = "".join((extract_text(item) or "") for item in value).strip()
            return joined_text or None
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                # 人员字段取姓名，忽略 mobile/email/open_id 等敏感或内部标识
                if "name" in item and item["name"]:
                    parts.append(str(item["name"]).strip())
                elif "text" in item and item["text"]:
                    parts.append(str(item["text"]).strip())
                elif "link" in item and item["link"]:
                    parts.append(str(item["link"]).strip())
                else:
                    text = extract_text(item)
                    if text:
                        parts.append(text)
            else:
                text = extract_text(item)
                if text:
                    parts.append(text)
        merged = "、".join(part for part in parts if part)
        return merged or None
    return str(value)


def extract_link_url(value: Any) -> str | None:
    """从飞书链接字段（dict 或 list）中提取 http/https 链接作为 source_url 候选。"""

    if isinstance(value, dict):
        link = value.get("link") or value.get("url")
        if isinstance(link, str) and link.startswith(("http://", "https://")):
            return link
    if isinstance(value, list):
        for item in value:
            url = extract_link_url(item)
            if url:
                return url
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return value
    return None


def parse_year(value: Any) -> int | None:
    """从年份或日期值中解析四位年份（仅接受 2000-2100），无法确定时返回 None（不猜测）。"""

    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        if number > 10_000_000_000:
            try:
                number = datetime.fromtimestamp(number / 1000, tz=timezone.utc).year
            except (OverflowError, OSError, ValueError):
                return None
        return number if 2000 <= number <= 2100 else None
    text = extract_text(value) or ""
    match = _YEAR_RE.search(text)
    if match:
        year = int(match.group(1))
        if 2000 <= year <= 2100:
            return year
    # 形如 "26级" 等不做猜测
    return None


def normalize_date_value(value: Any) -> str | None:
    """将更新时间归一为可读字符串：毫秒时间戳转 YYYY-MM-DD，其余保留原文本。"""

    if value is None:
        return None
    text = extract_text(value)
    if text is None or contact_service.is_empty_value(text):
        return None
    return text[:64]


def _split_directions(value: Any) -> list[str]:
    """将研究方向拆分为去重字符串列表：支持多选数组、顿号/逗号/分号/斜杠分隔文本。"""

    if value is None:
        return []
    raw_items: list[str] = []
    if isinstance(value, list):
        for item in value:
            text = extract_text(item)
            if text and text not in raw_items:
                raw_items.append(text)
    else:
        text = extract_text(value) or ""
        for part in re.split(r"[、,，;；/\n]+", text):
            part = part.strip()
            if part:
                raw_items.append(part)
    result: list[str] = []
    for item in raw_items:
        if contact_service.is_empty_value(item):
            continue
        if item not in result:
            result.append(item)
    return result


def looks_misplaced(field: str, value: Any) -> bool:
    """字段错位启发式判定：值语义与列名明显冲突时返回 True（不据此猜测，只做异常标记）。

    当前规则：`school` 列的值以“学院/系/研究院”结尾且不含“大学/学院”之外的学校特征；
    `college` 列为空而另一列包含“学院”时不自动回填，留待 extra_fields。
    """

    text = extract_text(value) or ""
    if field == "school":
        # 例如“学校”列填入“计算机科学与技术学院”：以学院/系结尾且不以“大学”结尾
        if text.endswith("学院") and not text.endswith("大学"):
            return True
        if text.endswith(("系", "研究院", "研究所")) and "大学" not in text:
            return True
    if field == "teacher" and ("大学" in text or text.endswith("学院")):
        return True
    return False


def _make_external_id(record_id: Any, fields: dict[str, Any]) -> str:
    """生成稳定 external_id：优先记录 ID，缺失时对字段内容做稳定 JSON 哈希。"""

    if record_id is not None and str(record_id).strip():
        return str(record_id).strip()[:128]
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str)
    return "hash:" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:32]


def normalize_record(
    fields: dict[str, Any] | None,
    *,
    record_id: Any = None,
    source_url: str | None = None,
    source_name: str = "",
    default_credibility: str = "pending_verification",
    fetched_at: str | None = None,
    applicable_year_hint: int | None = None,
) -> dict[str, Any]:
    """归一单条飞书多维表格记录（或通用字段映射）为统一条目结构。

    参数：`fields` 原始字段名→值映射；`record_id` 记录 ID；`source_url` 来源链接；`source_name` 来源名称；
    `default_credibility` 默认可信度；`fetched_at` 本次同步时间（ISO 字符串）；`applicable_year_hint` 数据源默认年份。
    返回：包含全部标准字段、`extra_fields`、`missing_fields`、`field_anomalies`、`external_id` 等的字典。
    """

    if not isinstance(fields, dict):
        fields = {}
    canonical: dict[str, Any] = {key: None for key in FIELD_LABELS}
    canonical["research_directions"] = []
    extra_fields: dict[str, Any] = {}
    anomalies: list[str] = []
    link_candidate: str | None = None

    for raw_key, raw_value in fields.items():
        matched = match_field(raw_key)
        if matched is None:
            # 未知列：保留到 extra_fields，字符串做联系方式脱敏，避免通过未知列泄露联系方式
            text_value = extract_text(raw_value)
            if isinstance(text_value, str):
                text_value = contact_service.mask_text(text_value)
            if not contact_service.is_empty_value(text_value):
                extra_fields[str(raw_key)] = text_value
            url = extract_link_url(raw_value)
            if url and link_candidate is None:
                link_candidate = url
            continue

        if matched == "research_directions":
            directions = _split_directions(raw_value)
            for item in directions:
                if item not in canonical["research_directions"]:
                    canonical["research_directions"].append(item)
            continue

        # 对链接字段提取候选 URL
        url = extract_link_url(raw_value)
        if url and matched not in {"source_updated_at"} and link_candidate is None:
            link_candidate = url

        if matched in {"applicable_year", "source_updated_at"}:
            if matched == "applicable_year":
                canonical["applicable_year"] = parse_year(raw_value)
            else:
                canonical["source_updated_at"] = normalize_date_value(raw_value)
            if contact_service.is_empty_value(raw_value):
                extra_fields.setdefault(str(raw_key), None)
            continue

        text_value = extract_text(raw_value)
        if contact_service.is_empty_value(text_value):
            # 空值：标准字段保持 None，记入缺失字段（不抛错）
            continue
        if looks_misplaced(matched, text_value):
            # 字段错位：保留原值到 extra_fields（脱敏），标准字段置空并标记异常
            anomalies.append(f"字段 `{raw_key}` 的值疑似属于其它字段，已保留原值并置空 `{FIELD_LABELS.get(matched, matched)}`")
            masked = contact_service.mask_text(str(text_value)) if matched != "contact_info" else "***"
            extra_fields[f"{raw_key}(疑似字段错位)"] = masked
            continue
        # 同一标准字段出现多次时，优先保留非空首个值，其余值写入 extra_fields 不丢失
        if canonical.get(matched):
            extra_fields.setdefault(f"{raw_key}(重复列)", contact_service.mask_text(str(text_value)))
            continue
        canonical[matched] = str(text_value).strip()

    # 适用年份：优先记录字段，其次数据源提示/更新时间解析；仍为空则明确标记 year_missing，不猜测
    if canonical.get("applicable_year") is None:
        if applicable_year_hint:
            canonical["applicable_year"] = int(applicable_year_hint)
        elif canonical.get("source_updated_at"):
            canonical["applicable_year"] = parse_year(canonical["source_updated_at"])

    missing: list[str] = []
    for field in _NORMALIZED_FIELDS:
        value = canonical.get(field)
        if field == "research_directions":
            if not value:
                missing.append(field)
        elif value in (None, ""):
            missing.append(field)
    if canonical.get("applicable_year") is None:
        missing.append("applicable_year")
    if anomalies:
        # 字段错位记录保留在 missing_fields 中显式标记，便于页面提示“字段缺失/待核验”
        missing.append("field_anomaly")

    # 可信度校验：非法值回退 pending_verification；年份缺失时不得标 official_verified
    credibility = default_credibility if default_credibility in VALID_CREDIBILITIES else "pending_verification"
    credibility_note = ""
    if credibility == "official_verified" and canonical.get("applicable_year") is None:
        credibility = "pending_verification"
        credibility_note = "未提供可用适用年份，已按年份校验规则降级为【待核验】；"

    school = canonical.get("school")
    college = canonical.get("college")
    teacher = canonical.get("teacher")
    title_parts = [part for part in (school, college, teacher) if part]
    title = " - ".join(title_parts) if title_parts else (
        "飞书知识库条目 " + _make_external_id(record_id, fields)[-8:]
    )
    summary_bits: list[str] = []
    for key in ("research_directions", "assessment_result", "reputation", "notes"):
        value = canonical.get(key)
        if isinstance(value, list) and value:
            summary_bits.append("、".join(value))
        elif value:
            summary_bits.append(str(value))
    summary = contact_service.mask_text("；".join(summary_bits)) if summary_bits else None

    final_source_url = source_url or link_candidate
    confidence_note = (
        credibility_note
        + (f"来自{source_name or '外部数据源'}同步，未逐条人工核验；"
        if source_name else "来自外部数据源同步，未逐条人工核验；")
        + (f"来源链接：{final_source_url}" if final_source_url else "来源链接暂缺")
    )

    # 联系方式原文仅保存在 `contact_info` 供后台内部最小必要使用，不进入 extra_fields/摘要
    contact_raw = canonical.get("contact_info")
    if contact_raw and contact_service.is_empty_value(contact_raw):
        contact_raw = None
    if canonical.get("contact_info") in (None, ""):
        canonical["contact_info"] = None

    tags = [tag for tag in [school, college] if tag]
    if canonical.get("research_directions"):
        tags.extend(canonical["research_directions"][:5])

    return {
        "external_id": _make_external_id(record_id, fields),
        "entry_type": "bitable_record",
        "title": title[:256],
        "summary": summary,
        "content": None,
        "school": canonical.get("school"),
        "college": canonical.get("college"),
        "teacher": canonical.get("teacher"),
        "research_directions": canonical.get("research_directions") or [],
        "assessment_result": canonical.get("assessment_result"),
        "contact_info": canonical.get("contact_info"),
        "notes": contact_service.mask_text(canonical.get("notes")),
        "reputation": contact_service.mask_text(canonical.get("reputation")),
        "discovery_channel": canonical.get("discovery_channel"),
        "extra_fields": extra_fields,
        "missing_fields": missing,
        "source_url": final_source_url,
        "source_name": source_name,
        "applicable_year": canonical.get("applicable_year"),
        "source_updated_at": canonical.get("source_updated_at"),
        "fetched_at": fetched_at,
        "credibility": credibility,
        "confidence_note": confidence_note,
        "tags": tags,
        "field_anomalies": anomalies,
    }


def normalize_document(
    *,
    document_id: str,
    title: str | None,
    content: str,
    source_url: str,
    source_name: str,
    fetched_at: str | None,
    default_credibility: str = "pending_verification",
) -> dict[str, Any]:
    """将飞书云文档内容归一为 `entry_type=document` 的知识条目字典。

    正文去除首尾空白；标题缺失时取正文首行或“飞书文档”；保留文档 URL 作为来源链接与同步时间。
    """

    text = (content or "").strip()
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    final_title = (title or "").strip() or (first_line[:120] if first_line else "飞书文档")
    summary = text[:300] if text else "文档内容为空或暂未解析到正文"
    credibility = default_credibility if default_credibility in VALID_CREDIBILITIES else "pending_verification"
    applicable_year = parse_year(final_title) or parse_year(text[:500])
    missing: list[str] = []
    if not text:
        missing.append("content")
    if applicable_year is None:
        missing.append("applicable_year")
    confidence_note = (
        f"来自{source_name or '飞书文档'}同步，未逐条人工核验；来源链接：{source_url}"
    )
    return {
        "external_id": f"doc:{document_id}",
        "entry_type": "document",
        "title": final_title[:256],
        "summary": contact_service.mask_text(summary),
        "content": contact_service.mask_text(text),
        "school": None,
        "college": None,
        "teacher": None,
        "research_directions": [],
        "assessment_result": None,
        "contact_info": None,
        "notes": None,
        "reputation": None,
        "discovery_channel": None,
        "extra_fields": {"document_id": document_id},
        "missing_fields": missing,
        "source_url": source_url,
        "source_name": source_name,
        "applicable_year": applicable_year,
        "source_updated_at": None,
        "fetched_at": fetched_at,
        "credibility": credibility,
        "confidence_note": confidence_note,
        "tags": ["飞书文档"],
        "field_anomalies": [],
    }
