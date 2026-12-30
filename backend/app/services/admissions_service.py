"""夏令营、预推免与推免招生信息检索服务。"""
from __future__ import annotations

import hashlib
import re
import threading
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError
from app.db.models import AdmissionNotice, AdmissionPullRun, KnowledgeEntry, utcnow
from app.knowledge.loader import get_loader
from app.knowledge.retrievers import search_camps
from app.services.common import meta_from_result, profile_to_dict, save_service_run
from app.services.credibility import CREDIBILITY_LABELS, CREDIBILITY_PRIORITY, flags_from_citations
from app.services.credential_service import load_baoyanwang_credentials, redact_sensitive, safe_public_url, validate_external_url
from app.services.narrative import generate_narrative
from app.services.postprocess import postprocess_ai_content
from app.services.profile_service import get_profile

SOURCE_TYPE_LABELS: dict[str, str] = {
    "local": "本地收录通知",
    "knowledge_entry": "知识库历史缓存",
    "baoyanwang": "保研信息网",
}
TYPE_VALUES = {"camp", "pre_recommend", "general"}

# 院校层次筛选：985 / 211（含 985）/ 中科院研究所；用于“只看 985/211/中科院研究所”场景
SCHOOL_985 = {
    "北京大学", "清华大学", "中国人民大学", "北京航空航天大学", "北京理工大学", "中国农业大学", "北京师范大学",
    "中央民族大学", "南开大学", "天津大学", "大连理工大学", "东北大学", "吉林大学", "哈尔滨工业大学", "复旦大学",
    "同济大学", "上海交通大学", "华东师范大学", "南京大学", "东南大学", "浙江大学", "中国科学技术大学",
    "厦门大学", "山东大学", "中国海洋大学", "武汉大学", "华中科技大学", "湖南大学", "中南大学", "中山大学",
    "华南理工大学", "四川大学", "电子科技大学", "重庆大学", "西安交通大学", "西北工业大学", "西北农林科技大学",
    "兰州大学", "国防科技大学",
}
SCHOOL_211_EXTRA = {
    "北京交通大学", "北京工业大学", "北京科技大学", "北京化工大学", "北京邮电大学", "北京林业大学", "北京中医药大学",
    "北京外国语大学", "中国传媒大学", "中央财经大学", "对外经济贸易大学", "北京体育大学", "中央音乐学院", "中国政法大学",
    "华北电力大学", "中国矿业大学（北京）", "中国石油大学（北京）", "中国地质大学（北京）", "天津医科大学", "河北工业大学",
    "太原理工大学", "内蒙古大学", "辽宁大学", "大连海事大学", "延边大学", "东北师范大学", "哈尔滨工程大学", "东北农业大学",
    "东北林业大学", "华东理工大学", "东华大学", "上海外国语大学", "上海财经大学", "上海大学", "第二军医大学", "苏州大学",
    "南京航空航天大学", "南京理工大学", "中国矿业大学", "河海大学", "江南大学", "南京农业大学", "中国药科大学", "南京师范大学",
    "安徽大学", "合肥工业大学", "福州大学", "南昌大学", "郑州大学", "中国地质大学（武汉）", "武汉理工大学", "华中农业大学",
    "华中师范大学", "中南财经政法大学", "湖南师范大学", "暨南大学", "华南师范大学", "海南大学", "广西大学", "四川农业大学",
    "西南交通大学", "西南财经大学", "西南大学", "贵州大学", "云南大学", "西藏大学", "西安电子科技大学", "长安大学",
    "陕西师范大学", "第四军医大学", "宁夏大学", "青海大学", "新疆大学", "石河子大学", "中国石油大学（华东）",
}
CAMPUS_SUFFIX_RE = re.compile(r"（[^）]*）|\([^)]*\)$")
CAMPUS_WORD_SUFFIXES = (
    "深圳国际研究生院", "深圳研究生院", "苏州校区", "深圳校区", "威海校区", "威海", "深圳", "苏州",
)


def base_school_name(school: str | None) -> str:
    """归一校名：去除校区/研究生院括号或后缀，便于 985/211 层次匹配。"""

    text = str(school or "").strip()
    if not text:
        return ""
    text = CAMPUS_SUFFIX_RE.sub("", text).strip()
    for suffix in CAMPUS_WORD_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)].strip()
            break
    return text


def school_tier_matches(school: str | None, school_tier: str | None) -> bool:
    """院校层次过滤：985 / 211 / cas（中科院研究所及中国科学院大学）。"""

    tier = str(school_tier or "").strip().lower()
    if not tier:
        return True
    raw = str(school or "").strip()
    if not raw:
        return False
    base = base_school_name(raw)
    if tier == "cas":
        return "中国科学院" in raw or "中科院" in raw or "研究所" in raw
    if tier == "985":
        return base in SCHOOL_985
    if tier == "211":
        return base in SCHOOL_985 or base in SCHOOL_211_EXTRA
    return True
_PULL_LOCK = threading.Lock()
_PULL_IN_FLIGHT = False

PULL_ERROR_MESSAGES: dict[str, str] = {
    "credential_missing": "尚未配置保研网账号或 Cookie",
    "invalid_credentials": "保研网账号或密码错误，旧数据已保留",
    "login_expired": "保研网登录状态已失效，旧数据已保留",
    "captcha_required": "站点要求验证码或人工验证，旧数据已保留",
    "rate_limited": "触发限流，请稍后重试，旧数据已保留",
    "page_structure_changed": "页面结构变化，旧数据已保留",
    "network_error": "无法连接保研网，旧数据已保留",
    "timeout": "保研网请求超时，旧数据已保留",
    "parse_error": "保研网返回内容无法解析，旧数据已保留",
    "insecure_transport": "明文传输登录已被禁止，请改用 HTTPS 或人工 Cookie，旧数据已保留",
    "invalid_url": "保研网地址配置无效，旧数据已保留",
}
PULL_ERROR_HINTS: dict[str, str] = {
    "credential_missing": "请先在运营控制台“运行配置”中设置保研网账号密码或 Cookie",
    "invalid_credentials": "请核对运行配置中的保研网账号密码后重试",
    "login_expired": "请更新保研网 Cookie 或账号密码后重试",
    "captcha_required": "站点要求验证码，请人工处理或更新 Cookie 后重试",
    "rate_limited": "请稍后重试",
    "page_structure_changed": "请人工核对解析器或在运营控制台人工录入更新条目",
    "network_error": "请检查服务器网络后重试",
    "timeout": "请稍后重试",
    "parse_error": "请稍后重试或人工核对站点内容",
    "insecure_transport": "请改用 HTTPS 或人工 Cookie",
    "invalid_url": "请检查保研网地址配置",
}
_PUBLIC_PULL_REASONS: dict[str, str] = {
    "credential_missing": "访问凭证未配置",
    "invalid_credentials": "账号或密码错误",
    "login_expired": "登录状态失效",
    "captcha_required": "需要验证码或人工验证",
    "rate_limited": "触发访问限频",
    "page_structure_changed": "站点页面结构变化",
    "network_error": "网络异常",
    "timeout": "请求超时",
    "parse_error": "返回内容无法解析",
    "insecure_transport": "明文传输已被禁止",
    "invalid_url": "配置地址无效",
}


def _serialize_camp(wrapped: dict[str, Any]) -> dict[str, Any]:
    """将知识条目包装转换为招生通知响应项，补齐院校/专业/时间/材料/链接/年份/可信度与来源字段。"""

    data = wrapped.get("data") or {}
    return {
        "id": wrapped.get("id"),
        "title": wrapped.get("title"),
        "type": data.get("type"),
        "school": data.get("school"),
        "college": data.get("college"),
        "majors": data.get("majors") or [],
        "research_directions": data.get("research_directions") or [],
        "requirements_text": data.get("requirements_text"),
        "registration_start": data.get("registration_start"),
        "registration_end": data.get("registration_end"),
        "event_start": data.get("event_start"),
        "event_end": data.get("event_end"),
        "materials": data.get("materials") or [],
        "official_url": data.get("official_url") or (wrapped.get("source") or {}).get("url"),
        "published_at": data.get("published_at"),
        "applicable_year": wrapped.get("applicable_year"),
        "credibility": wrapped.get("credibility"),
        "credibility_label": wrapped.get("credibility_label"),
        "confidence_note": wrapped.get("credibility_note"),
        "source": wrapped.get("source"),
    }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def classify_notice_type(title: str, tags: str | list[str] | None = None) -> str:
    """按标题/站点标签明确关键词保守分类，无法确定归 general；不根据摘要猜测。"""

    text = str(title or "")
    tag_text = " ".join(str(item) for item in tags) if isinstance(tags, list) else str(tags or "")
    haystack = f"{text} {tag_text}"
    if re.search(r"夏令营|冬令营|科学营|研训练营|暑期学校|开放日|优秀大学生|科研实践|科研训练|创新实践|冬季学校", haystack):
        return "camp"
    if re.search(r"预推免|预报名|九推", haystack):
        return "pre_recommend"
    if re.search(r"推免|推荐免试|接收|招收", haystack):
        return "general"
    return "general"


def _school_from_title(title: str) -> str | None:
    """从保研信息网常见标题格式【学校】——学院，或“学校2026年夏令营”中提取学校名（仅用于站点缺字段时兜底）。"""

    text = str(title or "")
    match = re.search(r"【([^】]{2,64})】", text)
    if match:
        return match.group(1).strip()
    match = re.match(r"^\s*([^\s，,。；;]{2,40}?)(?:20\d{2}\s*年|接收|夏令营|预推免|推免|优秀大学生|招生)", text)
    return match.group(1).strip() if match else None


def _safe_year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 2000 <= year <= 2100 else None


def _split_values(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()][:50]
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[,，、;；/|\n]", value) if item.strip()][:50]
    return []


def _notice_source(item: AdmissionNotice) -> dict[str, Any]:
    extra = item.extra_fields if isinstance(item.extra_fields, dict) else {}
    name = str(extra.get("source_name") or SOURCE_TYPE_LABELS.get(item.source_type, item.source_type))
    url = safe_public_url(str(extra.get("source_url") or item.official_url or ""))
    return {"name": name, "url": url}


def _notice_credibility_label(item: AdmissionNotice) -> str:
    label = CREDIBILITY_LABELS.get(item.credibility, "【待核验】")
    current_year = get_settings().resolved_current_year
    if item.type == "camp" and item.applicable_year is not None and item.applicable_year != current_year:
        if "历史参考" not in label:
            label = f"{label}（非当年，历史参考）"
    return label


def serialize_notice(item: AdmissionNotice) -> dict[str, Any]:
    """将名录 ORM 对象序列化为公开响应项（仅 http/https 链接，缺失字段如实返回）。"""

    extra = item.extra_fields if isinstance(item.extra_fields, dict) else {}
    official_link = safe_public_url(
        str(extra.get("byw_office_url") or extra.get("office_url") or item.official_url or "")
    ) or safe_public_url(item.official_url)
    return {
        "id": item.id,
        "external_id": item.external_id,
        "source_type": item.source_type,
        "source_type_label": SOURCE_TYPE_LABELS.get(item.source_type, item.source_type),
        "type": item.type if item.type in TYPE_VALUES else "general",
        "title": item.title,
        "summary": item.summary or "",
        "school": item.school,
        "college": item.college,
        "majors": item.majors or [],
        "research_directions": item.research_directions or [],
        "requirements_text": item.requirements_text,
        "registration_start": item.registration_start,
        "registration_end": item.registration_end,
        "event_start": item.event_start,
        "event_end": item.event_end,
        "materials": item.materials or [],
        "official_url": official_link,
        "published_at": item.published_at,
        "applicable_year": item.applicable_year,
        "credibility": item.credibility,
        "credibility_label": _notice_credibility_label(item),
        "confidence_note": item.confidence_note,
        "tags": item.tags or [],
        "missing_fields": item.missing_fields or [],
        "source": _notice_source(item),
    }


def _missing_fields(fields: dict[str, Any]) -> list[str]:
    names = (
        "summary", "school", "college", "majors", "research_directions",
        "requirements_text", "registration_end", "official_url", "applicable_year", "published_at",
    )
    return [name for name in names if not fields.get(name)]


def seed_local_notices(db: Session) -> int:
    """幂等迁移本地 camps.json 到统一名录表；已存在不覆盖，保留管理员下架状态。"""

    loader = get_loader()
    inserted = 0
    for item in loader.datasets.get("camps") or []:
        raw = item.model_dump() if hasattr(item, "model_dump") else {}
        extra_raw = getattr(item, "model_extra", {}) or {}
        item_id = str(raw.get("id") or "")
        if not item_id:
            continue
        external_id = f"local:{item_id}"
        exists = db.scalar(
            select(AdmissionNotice.id).where(
                AdmissionNotice.source_type == "local",
                AdmissionNotice.external_id == external_id,
            )
        )
        if exists:
            continue
        source = raw.get("source") or {}
        data = {
            "source_name": source.get("name") or "本地收录通知",
            "source_url": source.get("url") or raw.get("official_url") or "",
        }
        fields = {
            "summary": raw.get("summary"),
            "school": raw.get("school"),
            "college": raw.get("college"),
            "majors": raw.get("majors") or [],
            "research_directions": raw.get("research_directions") or [],
            "requirements_text": raw.get("requirements_text"),
            "registration_end": raw.get("registration_end"),
            "official_url": raw.get("official_url") or source.get("url"),
            "applicable_year": _safe_year(raw.get("applicable_year")),
            "published_at": raw.get("published_at"),
        }
        notice = AdmissionNotice(
            source_type="local",
            external_id=external_id,
            type=raw.get("type") if raw.get("type") in TYPE_VALUES else "general",
            title=str(raw.get("title") or "")[:256],
            summary=raw.get("summary"),
            school=raw.get("school"),
            college=raw.get("college"),
            majors=raw.get("majors") or [],
            research_directions=raw.get("research_directions") or [],
            materials=raw.get("materials") or [],
            tags=raw.get("tags") or [],
            requirements_text=raw.get("requirements_text"),
            registration_start=raw.get("registration_start"),
            registration_end=raw.get("registration_end"),
            event_start=raw.get("event_start"),
            event_end=raw.get("event_end"),
            published_at=raw.get("published_at"),
            official_url=fields["official_url"],
            applicable_year=fields["applicable_year"],
            extra_fields=data,
            missing_fields=_missing_fields(fields),
            credibility=raw.get("credibility") or "pending_verification",
            confidence_note=raw.get("confidence_note"),
            display_status="hidden" if extra_raw.get("hidden") else "visible",
            fetched_at=_utcnow(),
            source_updated_at=raw.get("updated_at") or raw.get("source_updated_at"),
        )
        db.add(notice)
        inserted += 1
    if inserted:
        db.commit()
    return inserted


def sync_camps_to_knowledge_entries(db: Session) -> dict[str, int]:
    """幂等同步 `camps.json` 中非隐藏的推免通知到知识库条目（知识库中心“知识条目”展示）。

    - 使用 `entry_type="camp"`、`external_id="camp:<id>"` 幂等 upsert，不删除历史条目；
    - 已被运营人工隐藏/下架（`display_status != visible`）或软删除的条目保持原状态，不覆盖；
    - 只写入 `camps.json` 已提供的字段，缺失字段保持空并记录 `missing_fields`，不编造。
    """

    loader = get_loader()
    now = _utcnow()
    counts = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    for item in loader.datasets.get("camps") or []:
        raw = item.model_dump() if hasattr(item, "model_dump") else {}
        extra_raw = getattr(item, "model_extra", {}) or {}
        item_id = str(raw.get("id") or "")
        if not item_id:
            continue
        if extra_raw.get("hidden"):
            counts["skipped"] += 1
            continue
        external_id = f"camp:{item_id}"
        existing = db.scalar(select(KnowledgeEntry).where(KnowledgeEntry.external_id == external_id))
        if existing is not None:
            if existing.display_status != "visible" or existing.deleted_at is not None:
                counts["skipped"] += 1
                continue
        source = raw.get("source") or {}
        source_url = safe_public_url(raw.get("official_url") or source.get("url"))
        title = str(raw.get("title") or item_id)[:256]
        summary = raw.get("summary")
        fields = {
            "title": title,
            "summary": summary,
            "content": raw.get("requirements_text") or summary,
            "school": raw.get("school"),
            "college": raw.get("college"),
            "research_directions": raw.get("research_directions") or [],
            "source_url": source_url,
            "source_name": source.get("name") or "本地收录通知",
            "applicable_year": _safe_year(raw.get("applicable_year")),
            "source_updated_at": raw.get("published_at") or raw.get("updated_at"),
            "credibility": raw.get("credibility") or "pending_verification",
            "confidence_note": raw.get("confidence_note"),
            "tags": raw.get("tags") or [],
            "missing_fields": _missing_fields(
                {
                    "summary": summary,
                    "school": raw.get("school"),
                    "college": raw.get("college"),
                    "majors": raw.get("majors") or [],
                    "research_directions": raw.get("research_directions") or [],
                    "requirements_text": raw.get("requirements_text"),
                    "registration_end": raw.get("registration_end"),
                    "official_url": source_url,
                    "applicable_year": _safe_year(raw.get("applicable_year")),
                    "published_at": raw.get("published_at"),
                }
            ),
        }
        if existing is None:
            db.add(
                KnowledgeEntry(
                    source_id=None,
                    external_id=external_id,
                    entry_type="camp",
                    discovery_channel="本地推免通知快照",
                    fetched_at=now,
                    display_status="visible",
                    **fields,
                )
            )
            counts["created"] += 1
            continue
        changed = False
        for key, value in fields.items():
            if getattr(existing, key) != value:
                setattr(existing, key, value)
                changed = True
        if changed:
            existing.fetched_at = now
            existing.updated_at = now
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    if counts["created"] or counts["updated"]:
        db.commit()
    return counts


def migrate_legacy_knowledge_entries(db: Session) -> int:
    """幂等迁移旧 KnowledgeEntry 中保研网/招生条目到统一名录表；原条目不删除不修改。"""

    rows = db.scalars(
        select(KnowledgeEntry).where(KnowledgeEntry.entry_type.in_(["baoyanwang_update", "camp"]))
    ).all()
    existing_external = {
        ext for ext in db.scalars(select(AdmissionNotice.external_id)).all()
    }
    inserted = 0
    for entry in rows:
        external_id = f"ke:{entry.external_id or entry.id}"
        if external_id in existing_external:
            continue
        url = safe_public_url(entry.source_url)
        notice_type = "camp" if entry.entry_type == "camp" else classify_notice_type(entry.title, entry.tags)
        fields = {
            "summary": entry.summary,
            "school": entry.school,
            "college": entry.college,
            "majors": [],
            "research_directions": entry.research_directions or [],
            "requirements_text": None,
            "registration_end": None,
            "official_url": url,
            "applicable_year": _safe_year(entry.applicable_year),
            "published_at": entry.source_updated_at,
        }
        notice = AdmissionNotice(
            source_type="knowledge_entry",
            external_id=external_id,
            type=notice_type,
            title=(entry.title or "未命名招生条目")[:256],
            summary=entry.summary,
            school=entry.school,
            college=entry.college,
            majors=[],
            research_directions=entry.research_directions or [],
            materials=[],
            tags=entry.tags or [],
            requirements_text=None,
            published_at=entry.source_updated_at,
            official_url=url,
            applicable_year=fields["applicable_year"],
            extra_fields={
                "source_name": entry.source_name or "知识库历史缓存",
                "source_url": url or "",
                "source_entry_id": entry.id,
            },
            missing_fields=_missing_fields(fields),
            credibility=entry.credibility or "pending_verification",
            confidence_note=entry.confidence_note,
            display_status=entry.display_status if entry.display_status in {"visible", "hidden", "offline"} else "visible",
            fetched_at=entry.fetched_at or _utcnow(),
            source_updated_at=entry.source_updated_at,
        )
        db.add(notice)
        existing_external.add(external_id)
        inserted += 1
    if inserted:
        db.commit()
    return inserted


def _normalize_pulled_item(item: dict[str, Any], *, now: datetime) -> dict[str, Any] | None:
    title = str(item.get("title") or "").strip()[:256]
    if not title:
        return None
    raw_url = str(item.get("url") or item.get("official_url") or "").strip()
    try:
        article_url = validate_external_url(raw_url, "official_url") if raw_url else None
    except AppError:
        article_url = None
    extra_raw = item.get("extra_fields") if isinstance(item.get("extra_fields"), dict) else {}
    # 保研信息网条目的“官网/报名入口”字段：优先作为跳转链接，文章页保留在 source_url
    raw_official = str(
        extra_raw.get("byw_office_url")
        or extra_raw.get("office_url")
        or extra_raw.get("byw_sign_up_url")
        or ""
    ).strip()
    official_url = article_url
    if raw_official:
        try:
            official_url = validate_external_url(raw_official, "official_url")[:512]
        except AppError:
            official_url = article_url
    extra_fields = {
        str(k)[:64]: (str(v)[:512] if isinstance(v, (str, int, float, bool)) else v)
        for k, v in extra_raw.items()
        if isinstance(k, str)
    }
    # 保研信息网接口的字段含义：college = 学校、academy = 学院/系所、major/academy_major = 招生专业。
    # 旧版映射把 college 当成学院导致 school 缺失、学院字段错位；这里按站点真实语义纠正并兼容旧自定义字段。
    byw_college = str(extra_raw.get("byw_college") or "").strip()
    byw_academy = str(extra_raw.get("byw_academy") or "").strip()
    title_school = _school_from_title(title)
    school = None
    for key in ("byw_school", "byw_university"):
        value = str(extra_raw.get(key) or "").strip()
        if value:
            school = value[:128]
            break
    if not school and byw_college:
        # 保研信息网官方字段：college 是学校；兼容旧测试/旧自定义数据中把学院误填进 byw_college 的情况。
        if title_school and not byw_academy and byw_college != title_school:
            school = title_school[:128]
        else:
            school = byw_college[:128]
    if not school:
        school = title_school
    college = byw_academy[:128] or None
    if college and school and college == school:
        college = None
    if not college and byw_college and byw_college != school:
        college = byw_college[:128]
    majors = _split_values(extra_raw.get("byw_major")) or []
    for major_item in _split_values(extra_raw.get("byw_academy_major")):
        if major_item not in majors:
            majors.append(major_item)
    majors = majors[:50]
    reg_start = str(extra_raw.get("byw_sign_up_start") or "").strip()[:32] or None
    reg_end = str(extra_raw.get("byw_sign_up_end") or "").strip()[:32] or None
    event_start = str(extra_raw.get("byw_start_time") or "").strip()[:32] or None
    event_end = str(extra_raw.get("byw_end_time") or "").strip()[:32] or None
    summary = str(item.get("summary") or "").strip() or None
    updated_at = str(item.get("updated_at") or "").strip()[:64] or None
    year = _safe_year(item.get("applicable_year"))
    external_id = str(item.get("external_id") or "").strip()[:128]
    if not external_id:
        external_id = "byw:" + hashlib.sha1((official_url or title).encode("utf-8")).hexdigest()[:32]
    fields = {
        "summary": summary,
        "school": school,
        "college": college,
        "majors": majors,
        "research_directions": [],
        "requirements_text": None,
        "registration_end": reg_end,
        "official_url": official_url,
        "applicable_year": year,
        "published_at": updated_at,
    }
    return {
        "source_type": "baoyanwang",
        "external_id": external_id,
        "type": classify_notice_type(title, extra_raw.get("byw_tags")),
        "title": title,
        "summary": summary,
        "school": school,
        "college": college,
        "majors": majors,
        "research_directions": [],
        "materials": [],
        "tags": list(dict.fromkeys(["保研信息网", "保研信息", *_split_values(extra_raw.get("byw_tags"))]))[:12],
        "requirements_text": None,
        "registration_start": reg_start,
        "registration_end": reg_end,
        "event_start": event_start,
        "event_end": event_end,
        "published_at": updated_at,
        "official_url": official_url,
        "applicable_year": year,
        "extra_fields": {**extra_fields, "source_url": article_url or ""},
        "missing_fields": _missing_fields(fields),
        "credibility": "pending_verification",
        "confidence_note": f"来自保研信息网拉取，未逐条人工核验；来源链接：{official_url or ''}".strip(),
        "fetched_at": now,
        "source_updated_at": updated_at,
        "display_status": "visible",
    }


def _upsert_notice(db: Session, data: dict[str, Any]) -> str:
    existing = db.scalar(
        select(AdmissionNotice).where(
            AdmissionNotice.source_type == data["source_type"],
            AdmissionNotice.external_id == data["external_id"],
        )
    )
    if existing is None:
        db.add(AdmissionNotice(**data))
        return "created"
    changed_keys: list[str] = []
    for key, value in data.items():
        if key in {"source_type", "external_id", "display_status", "fetched_at"}:
            continue
        if getattr(existing, key) != value:
            changed_keys.append(key)
    if changed_keys:
        for key in [*changed_keys, "fetched_at"]:
            setattr(existing, key, data.get(key, getattr(existing, key)))
        existing.updated_at = utcnow()
        return "updated"
    return "unchanged"


def _notice_dedupe_key(row: AdmissionNotice) -> str:
    """去重键：保研信息网条目优先使用文章详情 URL，兼容旧知识条目同文去重。"""

    extra = row.extra_fields if isinstance(row.extra_fields, dict) else {}
    article_url = str(extra.get("source_url") or "").strip()
    if row.source_type == "baoyanwang" and article_url:
        return article_url.rstrip("/").lower()
    return (row.official_url or article_url or "").strip().rstrip("/").lower()


def _dedupe_notices(rows: list[AdmissionNotice]) -> list[AdmissionNotice]:
    """按规范化 URL 去重；同一文章同时存在旧知识缓存与保研信息网条目时优先保留后者。"""

    priority = {"baoyanwang": 0, "local": 1, "knowledge_entry": 2}
    best: dict[str, AdmissionNotice] = {}
    for row in rows:
        key = _notice_dedupe_key(row)
        if not key:
            continue
        current = best.get(key)
        if current is None or priority.get(row.source_type, 9) < priority.get(current.source_type, 9):
            best[key] = row
    seen: set[str] = set()
    result: list[AdmissionNotice] = []
    for row in rows:
        key = _notice_dedupe_key(row)
        if not key:
            result.append(row)
            continue
        if key in seen:
            continue
        seen.add(key)
        result.append(best[key])
    return result


def _query_notices(
    db: Session,
    *,
    q: str | None = None,
    type: str | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    year: int | None = None,
    deadline_after: str | None = None,
    keyword: str | None = None,
    school_tier: str | None = None,
) -> list[AdmissionNotice]:
    stmt = select(AdmissionNotice).where(AdmissionNotice.display_status == "visible")
    if type:
        stmt = stmt.where(AdmissionNotice.type == type)
    rows = list(db.scalars(stmt.order_by(AdmissionNotice.created_at.asc(), AdmissionNotice.id.asc())).all())
    rows = _dedupe_notices(rows)
    q_norm = (q or keyword or "").strip().lower()
    school_norm = (school or "").strip().lower()
    college_norm = (college or "").strip().lower()
    major_norm = (major or "").strip().lower()
    deadline = None
    if deadline_after:
        try:
            deadline = date.fromisoformat(deadline_after[:10])
        except ValueError:
            deadline = None
    result: list[AdmissionNotice] = []
    for row in rows:
        if school_norm and school_norm not in (row.school or "").lower():
            continue
        if not school_tier_matches(row.school, school_tier):
            continue
        if college_norm and college_norm not in (row.college or "").lower():
            hay = " ".join([row.college or "", row.summary or "", row.title]).lower()
            if college_norm not in hay:
                continue
        if year is not None and row.applicable_year != year:
            continue
        if major_norm:
            hay = " ".join([*(row.majors or []), *(row.research_directions or []), row.title or "", row.summary or ""]).lower()
            if major_norm not in hay:
                continue
        if deadline is not None:
            end = None
            if row.registration_end:
                try:
                    end = date.fromisoformat(str(row.registration_end)[:10])
                except ValueError:
                    end = None
            if end is None or end < deadline:
                continue
        if q_norm:
            hay = " ".join(
                [
                    row.title or "", row.summary or "", row.school or "", row.college or "",
                    " ".join(row.majors or []), " ".join(row.research_directions or []),
                    row.requirements_text or "", " ".join(row.tags or []),
                ]
            ).lower()
            if q_norm not in hay:
                continue
        result.append(row)
    # 保研信息网条目优先保持站点原始顺序（_baoyanwang_order，由拉取时写入）；其他来源按可信度/年份排序
    baoyanwang_rows = [r for r in result if r.source_type == "baoyanwang"]
    other_rows = [r for r in result if r.source_type != "baoyanwang"]

    def _byw_order(row: AdmissionNotice) -> tuple[int, int]:
        extra = row.extra_fields if isinstance(row.extra_fields, dict) else {}
        raw_order = extra.get("_baoyanwang_order")
        try:
            order = int(raw_order)
            return (0, order)
        except (TypeError, ValueError):
            # 历史数据无站点序号时保持原有入库顺序（稳定排序），避免按年份打乱
            return (1, 0)

    baoyanwang_rows.sort(key=_byw_order)
    other_rows.sort(
        key=lambda r: (
            CREDIBILITY_PRIORITY.get(r.credibility, 99),
            -(r.applicable_year or 0),
            r.published_at or "",
        )
    )
    return baoyanwang_rows + other_rows


def _pull_meta(db: Session | None) -> dict[str, Any]:
    settings = get_settings()
    creds = load_baoyanwang_credentials()
    configured = bool((creds.get("cookie") or "").strip() or (creds.get("username") and creds.get("password")))
    last_run = None
    counts = {"local": 0, "knowledge_entry": 0, "baoyanwang": 0}
    if db is not None:
        try:
            last = db.scalars(
                select(AdmissionPullRun).order_by(AdmissionPullRun.started_at.desc())
            ).first()
            if last is not None:
                last_run = serialize_pull_run(last)
            for source_type, count in db.execute(
                select(AdmissionNotice.source_type, func.count()).group_by(AdmissionNotice.source_type)
            ).all():
                if source_type in counts:
                    counts[source_type] = int(count)
        except Exception:  # noqa: BLE001
            last_run = None
    last_status = last_run["status"] if last_run else "never"
    notice = None
    stale = False
    if last_run and last_run["status"] == "failed":
        stale = True
        reason = _PUBLIC_PULL_REASONS.get(last_run.get("error_code") or "", "最近一次拉取失败")
        notice = f"保研信息网最近一次拉取失败：{reason}；当前展示已保存名录"
    return {
        "last_pull_at": last_run["started_at"] if last_run else None,
        "last_success_at": last_run.get("finished_at") if last_run and last_run["status"] == "success" else None,
        "last_status": last_status,
        "notice": notice,
        "counts": counts,
        "credentials_configured": configured,
        "stale": stale,
        "base_url_configured": bool((settings.baoyanwang_base_url or "").strip()),
    }


def list_notices(
    db: Session,
    *,
    q: str | None = None,
    type: str | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    year: int | None = None,
    deadline_after: str | None = None,
    school_tier: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """公开名录检索：支持关键词/类型/学校/学院/专业/年份/截止时间与分页。"""

    if deadline_after:
        try:
            date.fromisoformat(deadline_after[:10])
        except ValueError as exc:
            raise AppError(422, "invalid_date", "deadline_after 需为 YYYY-MM-DD 格式") from exc
    if type and type not in TYPE_VALUES:
        raise AppError(422, "validation_error", "type 仅支持 camp/pre_recommend/general")
    try:
        rows = _query_notices(
            db,
            q=q,
            type=type,
            school=school,
            college=college,
            major=major,
            year=year,
            deadline_after=deadline_after,
            school_tier=school_tier,
        )
        meta = _pull_meta(db)
    except Exception:  # noqa: BLE001 - 数据库未初始化时回退本地 loader
        loader = get_loader()
        results = search_camps(
            type=type, school=school, college=college, major=major, year=year,
            keyword=q, deadline_after=deadline_after, limit=200, loader=loader,
        )
        items = [_serialize_camp(wrapped) for wrapped, _score in results]
        if school_tier:
            items = [item for item in items if school_tier_matches(item.get("school"), school_tier)]
        total = len(items)
        start = (page - 1) * page_size
        return {
            "items": items[start : start + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
            "meta": {
                "last_pull_at": None, "last_success_at": None, "last_status": "never",
                "notice": None, "counts": {"local": total, "knowledge_entry": 0, "baoyanwang": 0},
                "credentials_configured": False, "stale": False,
            },
        }
    items = [serialize_notice(row) for row in rows]
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "meta": meta,
    }


def serialize_pull_run(run: AdmissionPullRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status,
        "trigger_type": run.trigger_type,
        "operator_admin_id": run.operator_admin_id,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "items_fetched": run.items_fetched,
        "items_created": run.items_created,
        "items_updated": run.items_updated,
        "items_unchanged": run.items_unchanged,
        "items_skipped": run.items_skipped,
        "error_code": run.error_code,
        "error_message": run.error_message,
        "retryable": run.retryable,
        "manual_action_hint": run.manual_action_hint,
        "summary": run.summary,
    }


def pull_meta(db: Session) -> dict[str, Any]:
    meta = _pull_meta(db)
    meta["enabled"] = True
    return meta


def _acquire_pull_lock() -> bool:
    global _PULL_IN_FLIGHT
    with _PULL_LOCK:
        if _PULL_IN_FLIGHT:
            return False
        _PULL_IN_FLIGHT = True
        return True


def _release_pull_lock() -> None:
    global _PULL_IN_FLIGHT
    with _PULL_LOCK:
        _PULL_IN_FLIGHT = False


def is_pull_in_progress() -> bool:
    with _PULL_LOCK:
        return _PULL_IN_FLIGHT


def _finish_run_failed(run_id: str, code: str, retryable: bool) -> None:
    from app.db.session import get_session_factory

    session = get_session_factory()()
    try:
        run = session.get(AdmissionPullRun, run_id)
        if run is None:
            return
        message = PULL_ERROR_MESSAGES.get(code, "拉取失败，旧数据已保留")
        run.status = "failed"
        run.finished_at = utcnow()
        run.error_code = code
        run.error_message = redact_sensitive(message) or message
        run.retryable = retryable
        run.manual_action_hint = PULL_ERROR_HINTS.get(code, "请稍后重试")
        run.summary = f"拉取失败：{run.error_message}"
        session.commit()
    finally:
        session.close()


def execute_pull_run(
    run_id: str,
    *,
    max_items: int | None = None,
    adapter: Any | None = None,
    transport: Any | None = None,
) -> None:
    """执行一次保研网名录拉取：全部成功后才在单事务 upsert，失败保留旧数据并记录脱敏错误。"""

    from app.db.session import get_session_factory
    from app.services import baoyanwang_service, credential_service

    settings = get_settings()
    # 名录页需要覆盖保研信息网公开列表的完整当前快照；未显式指定时不沿用旧的 50 条调试上限。
    raw_limit = max_items if max_items is not None else 0
    limit = max(1, min(10000, int(raw_limit) if int(raw_limit or 0) > 0 else 10000))
    creds = credential_service.load_baoyanwang_credentials()
    if not ((creds.get("cookie") or "").strip() or (creds.get("username") and creds.get("password"))):
        _finish_run_failed(run_id, "credential_missing", False)
        _release_pull_lock()
        return
    own_adapter = adapter is None
    current_adapter = adapter or baoyanwang_service.HttpBaoyanwangAdapter(settings=settings, transport=transport)
    try:
        result = current_adapter.fetch_updates(creds, max_items=limit)
        raw_items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
        now = _utcnow()
        normalized = []
        for index, item in enumerate(raw_items):
            row = _normalize_pulled_item(item, now=now)
            if row is None:
                continue
            # 记录保研信息网原始列表顺序，供夏令营/预推免查询按站点顺序展示
            row.setdefault("extra_fields", {})["_baoyanwang_order"] = index
            normalized.append(row)
        session = get_session_factory()()
        try:
            counts = {"created": 0, "updated": 0, "unchanged": 0}
            for data in normalized:
                outcome = _upsert_notice(session, data)
                counts[outcome] += 1
            # 成功拉取后：旧的知识库缓存不再作为招生名录来源；保研信息网当前快照之外的旧站内条目下架。
            if normalized:
                fetched_ids = {str(data["external_id"]) for data in normalized}
                legacy_visible = session.scalars(
                    select(AdmissionNotice).where(
                        AdmissionNotice.source_type == "knowledge_entry",
                        AdmissionNotice.display_status == "visible",
                    )
                ).all()
                for row in legacy_visible:
                    row.display_status = "hidden"
                existing_byw = session.scalars(
                    select(AdmissionNotice).where(
                        AdmissionNotice.source_type == "baoyanwang",
                        AdmissionNotice.display_status == "visible",
                    )
                ).all()
                for row in existing_byw:
                    if row.external_id not in fetched_ids:
                        row.display_status = "hidden"
            run = session.get(AdmissionPullRun, run_id)
            if run is not None:
                run.status = "success"
                run.finished_at = utcnow()
                run.items_fetched = len(raw_items)
                run.items_created = counts["created"]
                run.items_updated = counts["updated"]
                run.items_unchanged = counts["unchanged"]
                run.items_skipped = int(result.get("skipped") or 0)
                run.error_code = None
                run.error_message = None
                run.retryable = False
                run.manual_action_hint = None
                summary = (
                    f"拉取成功：获取 {len(raw_items)} 条，新增 {counts['created']} 条、更新 {counts['updated']} 条、"
                    f"未变化 {counts['unchanged']} 条、跳过 {run.items_skipped} 条"
                )
                if len(raw_items) >= limit:
                    summary += f"；达到单次条数上限 {limit} 条"
                run.summary = summary
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    except baoyanwang_service.BaoyanwangError as exc:
        code = exc.code if exc.code in PULL_ERROR_MESSAGES else "parse_error"
        _finish_run_failed(run_id, code, bool(exc.retryable))
    except Exception:  # noqa: BLE001
        _finish_run_failed(run_id, "parse_error", False)
    finally:
        if own_adapter and hasattr(current_adapter, "close"):
            current_adapter.close()
        creds.clear()
        _release_pull_lock()


def create_pull_run(db: Session, *, operator_admin_id: str | None = None) -> AdmissionPullRun:
    """创建拉取记录（须先通过凭证/并发检查）。"""

    run = AdmissionPullRun(status="running", trigger_type="manual", operator_admin_id=operator_admin_id, summary="拉取进行中")
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def list_pull_runs(db: Session, *, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(AdmissionPullRun).order_by(AdmissionPullRun.started_at.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
    )
    total = int(db.scalar(select(func.count()).select_from(AdmissionPullRun)) or 0)
    return {"items": [serialize_pull_run(row) for row in rows], "total": total, "page": page, "page_size": page_size}


async def search_admissions(
    db: Session,
    user_id: str,
    *,
    type: str | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    year: int | None = None,
    keyword: str | None = None,
    deadline_after: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """夏令营与预推免检索服务：校验 `deadline_after` 日期格式（非法 422），按条件检索并生成

    非当年/无结果等中性 notices，调用模型或降级生成叙述，回填引用并落库 service_runs。
    """

    settings = get_settings()
    current_year = settings.resolved_current_year
    row = get_profile(db, user_id)
    profile = profile_to_dict(row)
    loader = get_loader()

    # 参数校验：deadline_after 必须为 YYYY-MM-DD，非法返回 422 invalid_date
    if deadline_after:
        try:
            date.fromisoformat(deadline_after[:10])
        except ValueError as exc:
            from app.core.errors import AppError

            raise AppError(422, "invalid_date", "deadline_after 需为 YYYY-MM-DD 格式") from exc

    effective_major = major or ((profile or {}).get("major") if not school else None)
    try:
        notice_rows = _query_notices(
            db,
            q=keyword,
            type=type,
            school=school,
            college=college,
            major=major,
            year=year,
            deadline_after=deadline_after,
        )[:limit]
    except Exception:  # noqa: BLE001
        notice_rows = []
    if notice_rows:
        items = [serialize_notice(row) for row in notice_rows]
        entries = [
            {
                "id": row.id,
                "title": row.title,
                "category": "camp",
                "credibility": row.credibility,
                "credibility_label": _notice_credibility_label(row),
                "credibility_note": row.confidence_note,
                "applicable_year": row.applicable_year,
                "source": _notice_source(row),
                "data": {
                    "type": row.type,
                    "school": row.school,
                    "college": row.college,
                    "summary": row.summary,
                },
            }
            for row in notice_rows
        ]
    else:
        results = search_camps(
            type=type,
            school=school,
            college=college,
            major=major,
            year=year,
            keyword=keyword,
            deadline_after=deadline_after,
            limit=limit,
            loader=loader,
        )
        entries = [wrapped for wrapped, _score in results]
        items = [_serialize_camp(wrapped) for wrapped in entries]

    # 数据来源与年份校验：按适用年份给出中性聚合提示
    notices: list[str] = []
    target_year = year or current_year
    current_items = [item for item in items if item.get("applicable_year") == current_year]
    if not items:
        notices.append("未检索到符合条件的夏令营/预推免/推免通知，请调整筛选条件后重试。")
    else:
        if year is not None and not any(item.get("applicable_year") == year for item in items):
            notices.append(f"未找到 {year} 年正式通知，以下展示其他年份资料。")
        elif year is None and not current_items:
            notices.append(f"尚未收录 {current_year} 年正式通知，以下展示其他年份资料。")
        non_current = [item for item in items if item.get("applicable_year") is not None and item.get("applicable_year") != current_year]
        if non_current:
            notices.append(f"其中 {len(non_current)} 条资料适用年份不是 {current_year} 年。")
        if target_year != current_year:
            notices.append("所选年份与当前年份不一致，请核对适用范围。")

    result, ctx = await generate_narrative(
        mode="admissions",
        question=" ".join(filter(None, [keyword, type, school, effective_major, "夏令营 预推免 通知"])),
        profile=profile,
        policy_entries=[],
        admission_entries=entries,
        extra_metadata={"current_year": current_year},
    )
    content, adjustments = postprocess_ai_content(result.content, ctx["citations"])
    credibility_flags = flags_from_citations(
        ctx["citations"],
        ["ai_suggestion"] + (["missing_info"] if not items else []),
    )

    response: dict[str, Any] = {
        "items": items,
        "notices": notices,
        "narrative": content,
        "citations": ctx["citations"],
        "credibility_flags": credibility_flags,
        "meta": meta_from_result(
            result,
            truncated_context=ctx["truncated_context"],
            credibility_adjusted=adjustments["credibility_adjusted"],
        ),
    }
    if adjustments["probability_adjusted"]:
        response["meta"]["probability_adjusted"] = True

    save_service_run(
        db,
        user_id,
        "admissions_search",
        {
            "type": type, "school": school, "college": college, "major": major,
            "year": year, "keyword": keyword, "deadline_after": deadline_after, "limit": limit,
        },
        response,
    )
    return response
