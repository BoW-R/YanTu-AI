"""导师评价与导师母表的同源匹配、归并与风评编号服务。

单一真相来源为 `mentor_import_service.merged_mentor_entries`（仓库内置 `mentors.csv/json` 与已导入导师）。
`CuratedLink(entry_kind='teacher_review')` 只承载“某位导师的一条评价”，通过显式 `mentor_id` 或运行时
`(归一学校, 归一姓名, 学院消歧)` 匹配归属到唯一导师；同一导师可关联多条评价，非空风评按
`(created_at, id)` 稳定排序、按归一化文本去重后连续编号为 `风评1/风评2…`。个人姓名类未匹配评价
可幂等补建最小导师记录，团队/方向/歧义评价保留原样供独立展示。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import CuratedLink, ImportedMentor, new_id, utcnow
from app.db.session import get_current_database_url, get_data_revision
from app.knowledge.loader import get_loader
from app.knowledge.mentor_title import clean_mentor_title
from app.knowledge.retrievers import tokenize_mentor_query
from app.services import mentor_import_service
from app.services.mentor_sync.dataset_builder import normalize_school
from app.services.perf_cache import MISS, BoundedLRUCache, SingleFlight, cache_enabled

# 明显是团队/实验室/方向而非个人姓名的关键词（仅在无同校同名候选时用于原因归类）
NON_PERSON_KEYWORDS = (
    "团队", "实验室", "研究所", "研究院", "研究中心", "中心", "学院", "学系", "系",
    "课题组", "方向", "工业", "智能网联", "人工智能", "网络",
)


# 归一化函数与数据库检索影子列共用同一实现，保证 Python 过滤与 SQL 下推逐字符等价
from app.db.search_normalizer import (  # noqa: E402
    normalize_college,
    normalize_name,
    normalize_review_text,
    normalize_text,
)


def review_reputation(link: CuratedLink) -> str:
    """读取一条评价的风评文本（去首尾空白）；无风评为空串。"""

    payload = getattr(link, "review_payload", None)
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("风评") or "").strip()


def review_teacher_title(link: CuratedLink) -> str:
    """读取评价中填写的真实职称/人才帽子文本（过滤抓取说明占位）。"""

    payload = getattr(link, "review_payload", None)
    school = getattr(link, "school", None)
    name = getattr(link, "teacher", None)
    if isinstance(payload, dict):
        for key in ("title", "职称", "人才帽子"):
            raw = str(payload.get(key) or "").strip()
            if raw:
                cleaned = clean_mentor_title(raw, school=school, name=name)
                if cleaned:
                    return cleaned
    raw = str(getattr(link, "teacher_title", None) or "").strip()
    return clean_mentor_title(raw, school=school, name=name) or ""


def candidate_summary(wrapped: dict[str, Any]) -> dict[str, Any]:
    """将导师包装条目扁平化为匹配候选/返回对象（仅公开字段，Title 清理占位）。"""

    data = wrapped.get("data") or {}
    return {
        "mentor_id": wrapped.get("id"),
        "name": data.get("name"),
        "school": data.get("school"),
        "college": data.get("college"),
        "title": clean_mentor_title(data.get("title"), school=data.get("school"), name=data.get("name")),
        "research_interests": list(data.get("research_interests") or []),
        "profile_source": data.get("profile_source") or (wrapped.get("source") or {}).get("url"),
        "homepage_status": data.get("homepage_status"),
        "public_contact": data.get("public_contact"),
    }


def _is_non_person(name: str) -> bool:
    """判断无匹配名称是否明显为团队/实验室/方向名。

    强结构词和长词组直接判为非个人；较短的方向词只在 4 个汉字以上时生效，
    避免把“方向忠”这类真实三字姓名误判为方向名。
    """

    text = str(name or "").strip()
    strong_keywords = ("团队", "实验室", "研究所", "研究院", "研究中心", "中心", "学院", "学系", "课题组")
    if any(keyword in text for keyword in strong_keywords):
        return True
    chinese = re.sub(r"[^一-鿿]", "", text)
    if len(chinese) > 5:
        return True
    if len(chinese) >= 4 and any(keyword in text for keyword in ("方向", "工业", "智能网联", "人工智能", "网络")):
        return True
    return False


class MentorIndex:
    """基于合并导师集合的归一索引：支持同校同名精确匹配与学院消歧。"""

    def __init__(self, entries: list[dict[str, Any]]):
        self.entries = entries
        self.by_id: dict[str, dict[str, Any]] = {}
        self.by_school_name: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        for wrapped in entries:
            data = wrapped.get("data") or {}
            mentor_id = str(wrapped.get("id") or "")
            if not mentor_id:
                continue
            self.by_id[mentor_id] = wrapped
            name_norm = normalize_name(data.get("name"))
            school_norm = normalize_school(data.get("school"))
            if name_norm:
                self.by_name.setdefault(name_norm, []).append(wrapped)
            if name_norm and school_norm:
                self.by_school_name.setdefault((school_norm, name_norm), []).append(wrapped)

    @classmethod
    def from_db(cls, db: Session, loader=None) -> "MentorIndex":
        """从合并导师集合构建索引（静态母表 + 已导入导师），按数据/知识快照版本缓存。"""

        loader = loader or get_loader()
        cache_key = (
            cls.__name__,
            get_current_database_url(),
            get_data_revision(),
            id(loader),
            loader.snapshot_version,
        )
        if cache_enabled():
            cached = _INDEX_CACHE.get(("mentor_index", cache_key))
            if cached is not MISS:
                return cached

        def _build() -> "MentorIndex":
            index = cls(mentor_import_service.merged_mentor_entries(db, loader))
            index._cache_key = cache_key
            if cache_enabled():
                _INDEX_CACHE.set(
                    ("mentor_index", cache_key), index, size=max(1024, len(index.entries) * 1200), ttl=None
                )
            return index

        return _INDEX_SINGLEFLIGHT.run(("mentor_index", cache_key), _build)

    def match(self, *, school: Any, name: Any, college: Any = "") -> dict[str, Any]:
        """匹配单个导师查询，返回 matched/ambiguous/unmatched/unmatched_non_person 及候选。"""

        name_norm = normalize_name(name)
        school_norm = normalize_school(school)
        college_norm = normalize_college(college)
        if not name_norm:
            return {
                "status": "unmatched",
                "mentor": None,
                "candidates": [],
                "same_name_candidates": [],
                "reason_code": "missing_name",
            }
        candidates = list(self.by_school_name.get((school_norm, name_norm), []))
        if not candidates:
            nationwide = [candidate_summary(item) for item in self.by_name.get(name_norm, [])[:5]]
            status = "unmatched_non_person" if _is_non_person(name) else "unmatched"
            return {
                "status": status,
                "mentor": None,
                "candidates": [],
                "same_name_candidates": nationwide,
                "reason_code": "unmatched_non_person" if status == "unmatched_non_person" else "no_same_school_match",
            }
        if len(candidates) == 1:
            return {
                "status": "matched",
                "mentor": candidate_summary(candidates[0]),
                "candidates": [],
                "same_name_candidates": [],
                "reason_code": "same_school_name",
            }
        if college_norm:
            exact = [
                item for item in candidates
                if normalize_college((item.get("data") or {}).get("college")) == college_norm
            ]
            if len(exact) == 1:
                return {
                    "status": "matched",
                    "mentor": candidate_summary(exact[0]),
                    "candidates": [],
                    "same_name_candidates": [],
                    "reason_code": "college_exact",
                }
            contains = [
                item for item in candidates
                if (
                    (item_college := normalize_college((item.get("data") or {}).get("college")))
                    and (college_norm in item_college or item_college in college_norm)
                )
            ]
            if len(contains) == 1:
                return {
                    "status": "matched",
                    "mentor": candidate_summary(contains[0]),
                    "candidates": [],
                    "same_name_candidates": [],
                    "reason_code": "college_contains",
                }
            if len(exact) > 1:
                candidates = exact
            elif contains:
                candidates = contains
        return {
            "status": "ambiguous",
            "mentor": None,
            "candidates": [candidate_summary(item) for item in candidates],
            "same_name_candidates": [],
            "reason_code": "same_school_name_ambiguous",
        }

    def resolve_link(self, link: CuratedLink) -> dict[str, Any]:
        """解析一条评价所属导师：显式 mentor_id 优先，其次按同校同名+学院消歧自动匹配。"""

        explicit_id = str(getattr(link, "mentor_id", None) or "").strip()
        if explicit_id:
            if explicit_id in self.by_id:
                return {
                    "status": "matched",
                    "mentor_id": explicit_id,
                    "mentor": candidate_summary(self.by_id[explicit_id]),
                    "reason_code": "explicit_mentor_id",
                }
            return {
                "status": "unmatched",
                "mentor_id": None,
                "mentor": None,
                "reason_code": "mentor_id_not_found",
            }
        result = self.match(
            school=getattr(link, "school", None),
            name=getattr(link, "teacher", None),
            college=getattr(link, "college", None),
        )
        mentor = result.get("mentor")
        return {
            "status": result["status"],
            "mentor_id": mentor.get("mentor_id") if mentor else None,
            "mentor": mentor,
            "reason_code": result.get("reason_code"),
        }


def _first_text(links: list[CuratedLink], getter) -> str:
    for link in links:
        value = str(getter(link) or "").strip()
        if value:
            return value
    return ""


def _review_mentor_profile(link: CuratedLink) -> dict[str, Any]:
    """提取评价中附带的导师公开资料，供归并时补齐导师母表空缺字段。"""

    payload = getattr(link, "review_payload", None)
    profile: dict[str, Any] = {}
    if isinstance(payload, dict):
        for key in ("summary", "lab", "recruitment_info", "recent_publications"):
            value = payload.get(key)
            if value not in (None, "", [], {}):
                profile[key] = value
    homepage = getattr(link, "homepage_url", None)
    if homepage:
        profile["profile_source"] = homepage
    return profile


def _fill_from_links(data: dict[str, Any], links: list[CuratedLink]) -> None:
    """用匹配评价为空缺的导师字段补空，不覆盖母表非空字段、不回写数据文件。"""

    if not data.get("college"):
        value = _first_text(links, lambda link: link.college)
        if value:
            data["college"] = value
    if not data.get("title"):
        value = _first_text(links, review_teacher_title)
        cleaned = clean_mentor_title(value, school=data.get("school"), name=data.get("name"))
        if cleaned:
            data["title"] = cleaned
    if not data.get("direction"):
        value = _first_text(links, lambda link: link.direction)
        if value:
            data["direction"] = value
    if not data.get("public_contact"):
        value = _first_text(links, lambda link: link.public_contact)
        if value:
            data["public_contact"] = value
    if not data.get("profile_source"):
        value = _first_text(links, lambda link: link.homepage_url or _review_mentor_profile(link).get("profile_source"))
        if value:
            data["profile_source"] = value
            if data.get("homepage_status") in (None, "", "missing"):
                data["homepage_status"] = "provided_unverified"
                data["homepage_source"] = "学生提交"
    if not data.get("summary"):
        value = _first_text(links, lambda link: _review_mentor_profile(link).get("summary"))
        if value:
            data["summary"] = value
    if not data.get("lab"):
        value = _first_text(links, lambda link: _review_mentor_profile(link).get("lab"))
        if value:
            data["lab"] = value
    if not data.get("recruitment_info"):
        value = _first_text(links, lambda link: _review_mentor_profile(link).get("recruitment_info"))
        if value:
            data["recruitment_info"] = value
    if not data.get("recent_publications"):
        for link in links:
            publications = _review_mentor_profile(link).get("recent_publications")
            if isinstance(publications, list) and publications:
                data["recent_publications"] = [
                    {"title": str(item).strip()} for item in publications if str(item).strip()
                ][:20]
                break
    extra_tags: list[str] = []
    for link in links:
        for tag in (getattr(link, "tags", None) or []):
            value = str(tag).strip()
            if value and value != "导师评价" and value not in extra_tags:
                extra_tags.append(value)
    if extra_tags:
        merged_tags = list(data.get("tags") or [])
        for tag in extra_tags:
            if tag not in merged_tags:
                merged_tags.append(tag)
        data["tags"] = merged_tags[:30]


def serialize_review_item(link: CuratedLink, review_no: int) -> dict[str, Any]:
    """将一条有风评的评价序列化为导师卡下的 reviews 条目。"""

    item = {
        "id": link.id,
        "review_no": review_no,
        "reputation": review_reputation(link),
        "source_name": link.source_name,
        "updated_date": link.updated_date,
        "created_by": link.created_by,
        "created_at": link.created_at.isoformat() if getattr(link, "created_at", None) else None,
    }
    profile = _review_mentor_profile(link)
    if profile:
        item["mentor_profile"] = profile
    return item


class ReviewMapping:
    """一次查询内构建的导师-评价归并结果（供公开接口与管理端复用）。"""

    def __init__(self, index: MentorIndex, rows: list[CuratedLink]):
        self.index = index
        self.rows: list[CuratedLink] = rows
        self.by_mentor: dict[str, list[CuratedLink]] = {}
        self.resolved: dict[str, dict[str, Any]] = {}
        self.unmatched: list[CuratedLink] = []
        self.reviews_by_mentor: dict[str, list[tuple[int, CuratedLink]]] = {}
        self.duplicates_by_mentor: dict[str, list[CuratedLink]] = {}
        self.number_by_link_id: dict[str, int] = {}
        self.fill_by_mentor: dict[str, dict[str, Any]] = {}
        self._build()

    def _build(self) -> None:
        # 按 (created_at, id) 稳定排序，保证风评编号客观稳定
        sorted_rows = sorted(
            self.rows,
            key=lambda row: (
                getattr(row, "created_at", None) is None,
                getattr(row, "created_at", None).isoformat() if getattr(row, "created_at", None) else "",
                str(row.id),
            ),
        )
        for row in sorted_rows:
            resolved = self.index.resolve_link(row)
            self.resolved[row.id] = resolved
            mentor_id = resolved.get("mentor_id")
            if not mentor_id:
                self.unmatched.append(row)
                continue
            self.by_mentor.setdefault(mentor_id, []).append(row)
        for mentor_id, links in self.by_mentor.items():
            numbered: list[tuple[int, CuratedLink]] = []
            duplicates: list[CuratedLink] = []
            seen_keys: set[str] = set()
            for link in links:
                key = normalize_review_text(review_reputation(link))
                if not key:
                    continue
                if key in seen_keys:
                    duplicates.append(link)
                    continue
                seen_keys.add(key)
                number = len(numbered) + 1
                numbered.append((number, link))
                self.number_by_link_id[str(link.id)] = number
            self.reviews_by_mentor[mentor_id] = numbered
            self.duplicates_by_mentor[mentor_id] = duplicates
            wrapped = self.index.by_id.get(mentor_id)
            if wrapped is not None:
                data = dict(wrapped.get("data") or {})
                _fill_from_links(data, links)
                self.fill_by_mentor[mentor_id] = data

    def fill_for(self, mentor_id: str) -> dict[str, Any]:
        """返回该导师经评价补空后的 data 副本。"""

        wrapped = self.index.by_id.get(mentor_id)
        if wrapped is None:
            return {}
        cached = self.fill_by_mentor.get(mentor_id)
        if cached is not None:
            return dict(cached)
        data = dict(wrapped.get("data") or {})
        _fill_from_links(data, self.by_mentor.get(mentor_id, []))
        self.fill_by_mentor[mentor_id] = data
        return dict(data)

    def reviews_for(self, mentor_id: str) -> list[dict[str, Any]]:
        """返回该导师的风评列表（仅非空风评，连续编号）。"""

        return [serialize_review_item(link, number) for number, link in self.reviews_by_mentor.get(mentor_id, [])]

    def review_count_for(self, mentor_id: str) -> int:
        return len(self.reviews_by_mentor.get(mentor_id, []))

    def next_review_no(self, mentor_id: str) -> int:
        return len(self.reviews_by_mentor.get(mentor_id, [])) + 1

    def duplicate_count_for(self, mentor_id: str) -> int:
        """被合并展示的同内容重复风评条数（保留于数据库供运营追溯）。"""

        return len(self.duplicates_by_mentor.get(mentor_id, []))

    def review_no_for_link(self, link_id: str) -> int | None:
        return self.number_by_link_id.get(str(link_id))

    def review_no_for_reputation(self, mentor_id: str, reputation: Any) -> int | None:
        """按归一化内容查找该导师下代表风评的展示编号。"""

        key = normalize_review_text(reputation)
        if not key:
            return None
        for number, link in self.reviews_by_mentor.get(mentor_id, []):
            if normalize_review_text(review_reputation(link)) == key:
                return number
        return None

    def matched_mentor_ids_for_text(self, q: str) -> set[str]:
        """返回去重后风评文本按归一化查询词全部命中的导师 id 集合。"""

        tokens = tokenize_mentor_query(q)
        if not tokens:
            return set()
        result: set[str] = set()
        for mentor_id, numbered in self.reviews_by_mentor.items():
            for _no, link in numbered:
                haystack = normalize_review_text(review_reputation(link))
                if haystack and all(token in haystack for token in tokens):
                    result.add(mentor_id)
                    break
        return result


def visible_teacher_review_rows(db: Session) -> list[CuratedLink]:
    """读取全部可见导师评价行（按创建时间与 id 稳定排序）。"""

    return list(
        db.scalars(
            select(CuratedLink)
            .where(
                CuratedLink.entry_kind == "teacher_review",
                CuratedLink.display_status == "visible",
            )
            .order_by(CuratedLink.created_at.asc(), CuratedLink.id.asc())
        ).all()
    )


_INDEX_CACHE = BoundedLRUCache(max_entries=16, max_bytes=32 * 1024 * 1024)
_MAPPING_CACHE = BoundedLRUCache(max_entries=16, max_bytes=64 * 1024 * 1024)
_INDEX_SINGLEFLIGHT = SingleFlight()
_MAPPING_SINGLEFLIGHT = SingleFlight()


def build_review_mapping(db: Session, *, index: MentorIndex | None = None, rows: list[CuratedLink] | None = None) -> ReviewMapping:
    """构建当前数据库的导师-评价归并映射；同数据版本/知识快照仅构建一次并跨请求复用。"""

    index = index or MentorIndex.from_db(db)
    if rows is not None:
        return ReviewMapping(index, rows)
    cache_key = getattr(index, "_cache_key", None)
    if cache_key is not None and cache_enabled():
        mapping_key = ("review_mapping", cache_key)
        cached = _MAPPING_CACHE.get(mapping_key)
        if cached is not MISS:
            return cached

        def _build() -> ReviewMapping:
            mapping = ReviewMapping(index, visible_teacher_review_rows(db))
            _MAPPING_CACHE.set(
                mapping_key,
                mapping,
                size=max(2048, (len(mapping.rows) + len(index.entries)) * 512),
                ttl=None,
            )
            return mapping

        return _MAPPING_SINGLEFLIGHT.run(mapping_key, _build)
    return ReviewMapping(index, visible_teacher_review_rows(db))


def unmatched_review_count(db: Session) -> int:
    """未匹配到导师母表的可见导师评价数量（用于公开 meta）。"""

    return len(build_review_mapping(db).unmatched)


def match_mentor_query(db: Session, *, school: str, name: str, college: str = "") -> dict[str, Any]:
    """公开匹配预览：返回匹配状态、导师、候选与当前风评数量。"""

    index = MentorIndex.from_db(db)
    result = index.match(school=school, name=name, college=college)
    mapping = build_review_mapping(db, index=index)
    mentor = result.get("mentor")
    mentor_id = mentor.get("mentor_id") if mentor else None
    result["review_count_for_mentor"] = mapping.review_count_for(mentor_id) if mentor_id else 0
    result["next_review_no"] = (result["review_count_for_mentor"] + 1) if mentor_id else 1
    result["will_auto_create"] = result.get("status") == "unmatched" and not _is_non_person(name)
    # 候选也补充各自的风评数量，便于前端选择
    for candidate in result.get("candidates") or []:
        candidate_id = candidate.get("mentor_id")
        candidate["review_count"] = mapping.review_count_for(candidate_id) if candidate_id else 0
    return result


def resolve_review_target(
    db: Session,
    *,
    school: str,
    teacher: str,
    college: str = "",
    requested_mentor_id: str | None = None,
    index: MentorIndex | None = None,
    mapping: ReviewMapping | None = None,
) -> dict[str, Any]:
    """确定一条新评价所属导师：显式 mentor_id 必须存在，否则自动匹配；返回匹配结果与下一条风评序号。"""

    index = index or MentorIndex.from_db(db)
    mapping = mapping or build_review_mapping(db, index=index)
    explicit_id = str(requested_mentor_id or "").strip()
    if explicit_id:
        if explicit_id not in index.by_id:
            raise AppError(422, "mentor_not_found", "指定的导师不存在或已下架")
        return {
            "status": "matched",
            "mentor": candidate_summary(index.by_id[explicit_id]),
            "mentor_id": explicit_id,
            "candidates": [],
            "same_name_candidates": [],
            "reason_code": "explicit_mentor_id",
            "review_no": mapping.next_review_no(explicit_id),
        }
    result = index.match(school=school, name=teacher, college=college)
    mentor = result.get("mentor")
    mentor_id = mentor.get("mentor_id") if mentor else None
    result["mentor_id"] = mentor_id
    result["review_no"] = mapping.next_review_no(mentor_id) if mentor_id else None
    return result


# ======================================================================================
# 个人姓名类未匹配评价自动补建最小导师总表记录（允许空字段）
# ======================================================================================

STUDENT_REVIEW_SOURCE_NAME = "学生评价补充"
STUDENT_REVIEW_CONFIDENCE_NOTE = "由学生提交的导师评价自动补建，未逐条人工核验"
SITE_REVIEW_SOURCE_NAME = "daoshipingjia.net 站点采集"
SITE_REVIEW_CONFIDENCE_NOTE = "由站点采集的导师评价自动补建，未逐条人工核验"
SITE_REVIEW_RECORD_ORIGIN = "site_collection"
SITE_REVIEW_EXTERNAL_ID_PREFIX = "daoshipingjia:"


def _minimal_mentor_external_id(school: Any, college: Any, name: Any, prefix: str = "review:") -> str:
    seed = f"{normalize_school(school)}|{normalize_college(college)}|{normalize_name(name)}"
    return prefix + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:32]


def _split_direction(value: Any) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[,，、;；]", text) if part.strip()][:12]


def _normalize_recent_publications(value: Any) -> list[dict[str, str]]:
    """将学生填写的近期论文/成果统一为结构化列表。"""

    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    for item in value[:20]:
        if isinstance(item, dict):
            title = str(item.get("title") or "").strip()[:300]
            if title:
                record = {"title": title}
                for key in ("venue", "year"):
                    if item.get(key):
                        record[key] = str(item[key]).strip()[:80]
                result.append(record)
        else:
            title = str(item or "").strip()[:300]
            if title:
                result.append({"title": title})
    return result


def materialize_person_mentor(
    db: Session,
    *,
    school: Any,
    name: Any,
    college: Any = "",
    title: Any = "",
    direction: Any = "",
    public_contact: Any = "",
    profile_source: Any = "",
    summary: Any = "",
    lab: Any = "",
    recruitment_info: Any = "",
    recent_publications: list[Any] | None = None,
    applicable_year: int | None = None,
    source_name: str | None = None,
    external_id_prefix: str | None = None,
    record_origin: str | None = None,
    source_url_label: str | None = None,
    tags: list[str] | None = None,
    confidence_note: str | None = None,
) -> tuple[ImportedMentor | None, bool]:
    """为个人姓名类未匹配评价幂等补建最小 ``ImportedMentor`` 记录（允许空字段）。

    返回 ``(row, created)``；若同一 ``(学校, 学院, 姓名)`` 已存在但被人工下架/删除，则不重复创建也不复活，
    返回 ``(None, False)`` 由调用方保持未匹配状态。默认来源/前缀保持学生评价补建语义；
    站点批量挂接可传入独立 ``source_name`` / ``external_id_prefix`` 区分来源。
    """

    school_clean = normalize_school(school)
    name_clean = str(name or "").strip()[:128]
    if not school_clean or not name_clean:
        return None, False
    if _is_non_person(name_clean):
        return None, False
    college_clean = normalize_college(college)
    effective_source = str(source_name or STUDENT_REVIEW_SOURCE_NAME).strip()[:120] or STUDENT_REVIEW_SOURCE_NAME
    effective_prefix = str(external_id_prefix or "review:")
    external_id = _minimal_mentor_external_id(school_clean, college_clean, name_clean, effective_prefix)
    existing = db.scalar(
        select(ImportedMentor).where(
            ImportedMentor.source_name == effective_source,
            ImportedMentor.external_id == external_id,
        )
    )
    if existing is not None:
        if existing.display_status == "visible" and existing.deleted_at is None:
            return existing, False
        return None, False
    effective_origin = str(record_origin or "student_review").strip() or "student_review"
    if effective_origin == SITE_REVIEW_RECORD_ORIGIN:
        # 站点来源自然键去重：同一 (学校, 学院, 姓名) 已由学生评价补建或运营导入时复用/不复活人工下架记录
        candidates = db.scalars(select(ImportedMentor).where(ImportedMentor.name == name_clean)).all()
        for candidate in candidates:
            if (
                normalize_school(candidate.school) == school_clean
                and normalize_college(candidate.college) == college_clean
            ):
                if candidate.display_status == "visible" and candidate.deleted_at is None:
                    return candidate, False
                return None, False
    title_clean = clean_mentor_title(title, school=school_clean, name=name_clean)
    direction_text = str(direction or "").strip()[:512] or None
    contact_text = str(public_contact or "").strip()[:512] or None
    profile_source_text = str(profile_source or "").strip()[:512] or None
    summary_text = str(summary or "").strip()[:500] or None
    lab_text = str(lab or "").strip()[:200] or None
    recruitment_text = str(recruitment_info or "").strip()[:1000] or None
    publications = _normalize_recent_publications(recent_publications)
    interests = _split_direction(direction_text)
    missing_fields = [
        field for field, value in (
            ("college", college_clean or None),
            ("title", title_clean),
            ("research_interests", interests or None),
            ("public_contact", contact_text),
            ("profile_source", profile_source_text),
            ("summary", summary_text),
            ("lab", lab_text),
            ("recruitment_info", recruitment_text),
            ("recent_publications", publications or None),
        ) if not value
    ]
    now = utcnow()
    row = ImportedMentor(
        source_name=effective_source,
        external_id=external_id,
        name=name_clean,
        school=school_clean,
        college=college_clean or None,
        title=title_clean,
        research_interests=interests,
        lab=lab_text,
        recent_publications=publications,
        public_contact=contact_text,
        recruitment_info=recruitment_text,
        profile_source=profile_source_text,
        summary=summary_text,
        notes=None,
        extra_fields={
            "record_origin": effective_origin,
            "direction": direction_text,
            "homepage_status": "provided_unverified" if profile_source_text else None,
            "homepage_source": "学生提交" if profile_source_text else None,
            "homepage_note": None,
        },
        missing_fields=missing_fields,
        source_url=profile_source_text,
        source_url_label=str(source_url_label or effective_source),
        applicable_year=applicable_year,
        credibility="pending_verification",
        confidence_note=str(confidence_note or STUDENT_REVIEW_CONFIDENCE_NOTE),
        tags=list(tags) if tags else [effective_source],
        import_batch_id=None,
        display_status="visible",
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row, True


def resolve_or_create_mentor_for_review(
    db: Session,
    *,
    school: str,
    teacher: str,
    college: str = "",
    requested_mentor_id: str | None = None,
    teacher_title: str = "",
    direction: str = "",
    public_contact: str = "",
    profile_source: str = "",
    summary: str = "",
    lab: str = "",
    recruitment_info: str = "",
    recent_publications: list[str] | None = None,
    tags: list[str] | None = None,
    applicable_year: int | None = None,
) -> dict[str, Any]:
    """提交评价时的匹配入口：匹配失败的个人姓名类评价自动补建最小导师记录并绑定。"""

    index = MentorIndex.from_db(db)
    mapping = build_review_mapping(db, index=index)
    target = resolve_review_target(
        db,
        school=school,
        teacher=teacher,
        college=college,
        requested_mentor_id=requested_mentor_id,
        index=index,
        mapping=mapping,
    )
    target["mentor_created"] = False
    target["merged_duplicate"] = False
    if not requested_mentor_id and target.get("status") == "unmatched":
        row, created = materialize_person_mentor(
            db,
            school=school,
            name=teacher,
            college=college,
            title=teacher_title,
            direction=direction,
            public_contact=public_contact,
            profile_source=profile_source,
            summary=summary,
            lab=lab,
            recruitment_info=recruitment_info,
            recent_publications=recent_publications,
            applicable_year=applicable_year,
            tags=[STUDENT_REVIEW_SOURCE_NAME, *(tags or [])][:20],
        )
        if row is not None:
            summary = candidate_summary(mentor_import_service._imported_wrapped(row))
            target.update(
                {
                    "status": "matched",
                    "mentor_id": row.id,
                    "mentor": summary,
                    "reason_code": "student_review_materialized",
                    "mentor_created": created,
                    "review_no": mapping.next_review_no(row.id),
                }
            )
    return target


def materialize_unmatched_person_reviews(
    db: Session,
    *,
    apply: bool = True,
    actor_username: str | None = None,
) -> dict[str, Any]:
    """扫描历史未匹配的导师评价，为个人姓名类评价幂等补建最小导师记录并回写 mentor_id。

    团队/实验室/方向类（``unmatched_non_person``）、同校同名歧义（``ambiguous``）与显式指定但不存在
    的记录一律跳过；默认 ``apply=True``，传 ``apply=False`` 时只做 dry-run 统计不写库。
    """

    _ = actor_username
    index = MentorIndex.from_db(db)
    mapping = build_review_mapping(db, index=index)
    stats: dict[str, Any] = {
        "scanned": len(mapping.unmatched),
        "applied": bool(apply),
        "would_create": 0,
        "matched_created": 0,
        "linked_reviews": 0,
        "skipped_non_person": 0,
        "skipped_ambiguous": 0,
        "skipped_explicit": 0,
        "already": 0,
        "errors": 0,
        "created_ids": [],
    }
    for link in mapping.unmatched:
        if str(getattr(link, "mentor_id", None) or "").strip():
            stats["skipped_explicit"] += 1
            continue
        resolved = mapping.resolved.get(link.id) or {}
        status = resolved.get("status")
        if status == "unmatched_non_person" or _is_non_person(getattr(link, "teacher", "") or ""):
            stats["skipped_non_person"] += 1
            continue
        if status == "ambiguous":
            stats["skipped_ambiguous"] += 1
            continue
        if status != "unmatched":
            stats["errors"] += 1
            continue
        if not apply:
            stats["would_create"] += 1
            continue
        payload = {
            "school": getattr(link, "school", "") or "",
            "name": getattr(link, "teacher", "") or "",
            "college": getattr(link, "college", "") or "",
            "title": review_teacher_title(link),
            "direction": getattr(link, "direction", "") or "",
            "public_contact": getattr(link, "public_contact", "") or "",
        }
        row, created = materialize_person_mentor(db, **payload)
        if row is None:
            stats["errors"] += 1
            continue
        link.mentor_id = row.id
        if created:
            stats["matched_created"] += 1
            stats["created_ids"].append(row.id)
        else:
            stats["already"] += 1
        stats["linked_reviews"] += 1
    if apply:
        db.flush()
        db.commit()
    return stats


def _build_site_imported_mentor(*, school: str, name: str, college: str) -> ImportedMentor | None:
    """构建站点来源的最小 ImportedMentor 行（不执行数据库查询/flush，供批量挂接复用）。"""

    school_clean = normalize_school(school)
    name_clean = str(name or "").strip()[:128]
    if not school_clean or not name_clean or _is_non_person(name_clean):
        return None
    college_clean = normalize_college(college)
    external_id = _minimal_mentor_external_id(
        school_clean, college_clean, name_clean, SITE_REVIEW_EXTERNAL_ID_PREFIX
    )
    missing_fields = [
        "title",
        "research_interests",
        "public_contact",
        "profile_source",
        "summary",
        "lab",
        "recruitment_info",
        "recent_publications",
    ]
    if not college_clean:
        missing_fields.insert(0, "college")
    now = utcnow()
    return ImportedMentor(
        id=new_id(),
        source_name=SITE_REVIEW_SOURCE_NAME,
        external_id=external_id,
        name=name_clean,
        school=school_clean,
        college=college_clean or None,
        title=None,
        research_interests=[],
        lab=None,
        recent_publications=[],
        public_contact=None,
        recruitment_info=None,
        profile_source=None,
        summary=None,
        notes=None,
        extra_fields={
            "record_origin": SITE_REVIEW_RECORD_ORIGIN,
            "direction": None,
            "homepage_status": None,
            "homepage_source": None,
            "homepage_note": None,
        },
        missing_fields=missing_fields,
        source_url=None,
        source_url_label=SITE_REVIEW_SOURCE_NAME,
        applicable_year=None,
        credibility="pending_verification",
        confidence_note=SITE_REVIEW_CONFIDENCE_NOTE,
        tags=[SITE_REVIEW_SOURCE_NAME, "导师评价"],
        import_batch_id=None,
        display_status="visible",
        created_at=now,
        updated_at=now,
    )


def bind_unmatched_person_builtin_reviews(
    db: Session,
    *,
    apply: bool = True,
    source_names: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """对内置来源的个人姓名类未匹配导师评价幂等挂接/补建最小导师记录。

    仅处理 ``created_by='builtin'``、可见、无 ``mentor_id`` 的 ``teacher_review`` 条目，默认仅针对
    站点采集来源（``daoshipingjia.net 站点采集``），不触碰历史学生未匹配评价与团队/方向/歧义条目：
    - 匹配到既有导师 -> 写入 ``mentor_id``；
    - 个人姓名类未匹配 -> 幂等补建允许空字段的 ``ImportedMentor`` 并绑定；
    - 团队/方向类（``unmatched_non_person``）与同校同名歧义（``ambiguous``）只计数不挂靠。

    批量性能说明：一次性预加载既有 ``ImportedMentor`` 与待处理评价，按
    ``(学校, 学院, 姓名)`` 分组后每组最多创建一条补建导师、最后统一 flush/commit，避免
    全量站点评价（数万条）逐条 SELECT + flush 造成启动超时。
    """

    effective_sources = tuple(source_names or (SITE_REVIEW_SOURCE_NAME,))
    stats: dict[str, Any] = {
        "scanned": 0,
        "applied": bool(apply),
        "matched_existing": 0,
        "would_create": 0,
        "matched_created": 0,
        "linked_existing": 0,
        "linked_reviews": 0,
        "skipped_non_person": 0,
        "skipped_ambiguous": 0,
        "skipped_invalid": 0,
        "errors": 0,
        "created_ids": [],
    }
    index = MentorIndex.from_db(db)
    rows = list(
        db.scalars(
            select(CuratedLink)
            .where(
                CuratedLink.created_by == "builtin",
                CuratedLink.entry_kind == "teacher_review",
                CuratedLink.display_status == "visible",
                CuratedLink.mentor_id.is_(None),
                CuratedLink.source_name.in_(effective_sources),
            )
            .order_by(CuratedLink.id.asc())
        ).all()
    )
    stats["scanned"] = len(rows)
    if not rows:
        return stats

    existing_by_ext: dict[tuple[str, str], ImportedMentor] = {}
    existing_by_natural: dict[tuple[str, str, str], ImportedMentor] = {}
    if apply:
        # 预加载既有导入导师，按站点自然键（学校+学院+姓名）和来源 external_id 双索引；
        # 与 materialize_person_mentor 的幂等/不复活语义保持一致。
        for mentor in db.scalars(select(ImportedMentor)).all():
            existing_by_ext[(str(mentor.source_name or ""), str(mentor.external_id or ""))] = mentor
            natural_key = (
                normalize_school(mentor.school),
                str(mentor.name or ""),
                normalize_college(mentor.college),
            )
            existing_by_natural.setdefault(natural_key, mentor)

    # 分组缓存：key -> (mentor 对象或 None, 是否本次新建)
    group_cache: dict[tuple[str, str, str], tuple[ImportedMentor | None, bool]] = {}
    new_mentors: list[ImportedMentor] = []
    for link in rows:
        if str(getattr(link, "mentor_id", None) or "").strip():
            continue
        result = index.match(
            school=getattr(link, "school", None),
            name=getattr(link, "teacher", None),
            college=getattr(link, "college", None),
        )
        status = result.get("status")
        mentor = result.get("mentor")
        mentor_id = mentor.get("mentor_id") if isinstance(mentor, dict) else None
        if status == "matched" and mentor_id:
            stats["matched_existing"] += 1
            stats["linked_reviews"] += 1
            if apply:
                link.mentor_id = mentor_id
            continue
        if status == "unmatched_non_person" or _is_non_person(getattr(link, "teacher", "") or ""):
            stats["skipped_non_person"] += 1
            continue
        if status == "ambiguous":
            stats["skipped_ambiguous"] += 1
            continue
        if status != "unmatched":
            stats["skipped_invalid"] += 1
            continue
        if not apply:
            stats["would_create"] += 1
            continue

        school_clean = normalize_school(getattr(link, "school", ""))
        name_clean = str(getattr(link, "teacher", "") or "").strip()[:128]
        if not school_clean or not name_clean:
            stats["errors"] += 1
            continue
        college_clean = normalize_college(getattr(link, "college", ""))
        key = (school_clean, name_clean, college_clean)
        cached = group_cache.get(key)
        if cached is None:
            external_id = _minimal_mentor_external_id(
                school_clean, college_clean, name_clean, SITE_REVIEW_EXTERNAL_ID_PREFIX
            )
            found = existing_by_ext.get((SITE_REVIEW_SOURCE_NAME, external_id))
            if found is None:
                found = existing_by_natural.get(key)
            if found is not None:
                if found.display_status == "visible" and found.deleted_at is None:
                    group_cache[key] = (found, False)
                    cached = (found, False)
                else:
                    group_cache[key] = (None, False)
                    cached = (None, False)
            else:
                created_row = _build_site_imported_mentor(
                    school=school_clean, name=name_clean, college=college_clean
                )
                if created_row is None:
                    group_cache[key] = (None, False)
                    cached = (None, False)
                else:
                    db.add(created_row)
                    new_mentors.append(created_row)
                    existing_by_ext[(SITE_REVIEW_SOURCE_NAME, created_row.external_id)] = created_row
                    existing_by_natural[key] = created_row
                    group_cache[key] = (created_row, True)
                    cached = (created_row, True)

        mentor_row, is_new = cached
        if mentor_row is None:
            stats["errors"] += 1
            continue
        link.mentor_id = mentor_row.id
        stats["linked_reviews"] += 1
        if is_new:
            stats["matched_created"] += 1
            stats["created_ids"].append(mentor_row.id)
        else:
            stats["linked_existing"] += 1

    if apply:
        db.flush()
        db.commit()
    return stats
