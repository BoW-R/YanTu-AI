"""知识库公开只读查询路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.api.deps import DbSession
from app.db.session import get_current_database_url, get_data_revision
from app.services.runtime_config_service import get_config_revision, get_effective_settings as get_settings
from app.services.perf_cache import cached_json_response
from app.knowledge.loader import get_loader
from app.knowledge.models import CampItem, MentorItem, PolicyItem, UniversityItem
from app.knowledge.retrievers import search_camps, search_mentors
from app.services.credibility import CREDIBILITY_PRIORITY
from app.services import mentor_import_service, mentor_review_service

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _normalize(value: str | None) -> str:
    """统一小写并去除首尾空白，用于公开查询接口的宽松匹配。"""

    return str(value or "").strip().lower()


def _paginate(items: list, limit: int, offset: int) -> dict:
    """对列表做切片分页，返回统一结构 `{items, total, limit, offset}`。"""

    total = len(items)
    return {"items": items[offset : offset + limit], "total": total, "limit": limit, "offset": offset}


@router.get("/meta")
def knowledge_meta():
    """知识库元信息接口 `GET /api/knowledge/meta`（公开只读）。


    返回 manifest 版本/更新时间/快照说明、各数据集计数、非法条目列表 `invalid_entries` 与文件计数。
    """

    loader = get_loader()
    return {
        "version": loader.manifest.get("version"),
        "updated_at": loader.manifest.get("updated_at"),
        "snapshot_note": loader.manifest.get("snapshot_note"),
        "counts": loader.counts(),
        "invalid_entries": loader.invalid_entries,
        "files": loader.manifest.get("files"),
    }


@router.get("/policies")
def list_policies(
    school: str | None = None,
    college: str | None = None,
    year: int | None = None,
    q: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """政策列表接口 `GET /api/knowledge/policies`（公开只读，需登录无关）。


    支持 `school`、`college`、`year`、`q` 关键词与分页参数；按可信度优先级与适用年份倒序排序，
    返回统一包装（含 source、applicable_year、credibility_label 与 data）。
    """

    loader = get_loader()
    school_norm = _normalize(school)
    college_norm = _normalize(college)
    q_norm = _normalize(q)
    cache_key = (
        "policies",
        school_norm,
        college_norm,
        year,
        q_norm,
        limit,
        offset,
        loader.snapshot_version,
        get_config_revision(),
    )

    def _build() -> dict:
        ordered = loader.policies_sorted
        if not (school_norm or college_norm or year is not None or q_norm):
            page_items = ordered[offset : offset + limit]
            total = len(ordered)
            current_year = get_settings().resolved_current_year
            wrapped = [loader.wrap(item, "policy", current_year=current_year) for item in page_items]
            return {"items": wrapped, "total": total, "limit": limit, "offset": offset}
        filtered: list[PolicyItem] = []
        for item in ordered:
            if school_norm and school_norm not in _normalize(item.school):
                continue
            if college_norm and item.scope == "college" and college_norm not in _normalize(item.college):
                continue
            if year is not None and item.policy_year != year and item.applicable_year != year:
                continue
            if q_norm:
                haystack = _normalize(
                    " ".join([item.title, item.summary or "", " ".join(item.tags), " ".join(c.text for c in item.clauses)])
                )
                if q_norm not in haystack:
                    continue
            filtered.append(item)
        page_items = filtered[offset : offset + limit]
        current_year = get_settings().resolved_current_year
        wrapped = [loader.wrap(item, "policy", current_year=current_year) for item in page_items]
        return {"items": wrapped, "total": len(filtered), "limit": limit, "offset": offset}

    return cached_json_response("public_knowledge", cache_key, _build)


@router.get("/universities")
def list_universities(
    q: str | None = None,
    region: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """院校列表接口 `GET /api/knowledge/universities`（公开只读）。


    支持 `q` 全文关键词与 `region` 地域过滤、分页，返回统一知识条目包装。
    """

    loader = get_loader()
    q_norm = _normalize(q)
    region_norm = _normalize(region)
    cache_key = ("universities", q_norm, region_norm, limit, offset, loader.snapshot_version, get_config_revision())

    def _build() -> dict:
        filtered: list[UniversityItem] = []
        for item in loader.datasets["universities"]:
            if not isinstance(item, UniversityItem):
                continue
            if region_norm and region_norm not in _normalize(item.region):
                continue
            if q_norm and q_norm not in _normalize(str(item.model_dump())):
                continue
            filtered.append(item)
        page_items = filtered[offset : offset + limit]
        current_year = get_settings().resolved_current_year
        wrapped = [loader.wrap(item, "university", current_year=current_year) for item in page_items]
        return {"items": wrapped, "total": len(filtered), "limit": limit, "offset": offset}

    return cached_json_response("public_knowledge", cache_key, _build)


@router.get("/camps")
def list_camps(
    type: str | None = None,
    school: str | None = None,
    college: str | None = None,
    major: str | None = None,
    year: int | None = None,
    keyword: str | None = None,
    deadline_after: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """夏令营/预推免列表接口 `GET /api/knowledge/camps`（公开只读）。


    复用 `search_camps` 的类型/学校/学院/专业/年份/关键词/截止时间过滤与相关度排序，再分页输出。
    """

    loader = get_loader()
    cache_key = (
        "camps",
        type,
        school,
        college,
        major,
        year,
        keyword,
        deadline_after,
        limit,
        offset,
        loader.snapshot_version,
        get_config_revision(),
    )

    def _build() -> dict:
        results = search_camps(
            type=type,
            school=school,
            college=college,
            major=major,
            year=year,
            keyword=keyword,
            deadline_after=deadline_after,
            limit=200,
            loader=loader,
        )
        wrapped = [item for item, _score in results]
        return _paginate(wrapped, limit, offset)

    return cached_json_response("public_knowledge", cache_key, _build)


@router.get("/mentors/options")
def list_mentor_options(
    db: DbSession,
    school: str | None = None,
    college: str | None = None,
    q: str | None = None,
):
    """轻量导师选项列表：与主列表共用统一导师总表序列化与排序（保留旧扁平别名兼容）。

    返回 `items[].data` 规范字段（空值固定为 null/[]）与 review_count；顶层扁平键为 deprecated 兼容别名，
    值与 `data` 同源。
    """

    loader = get_loader()
    cache_key = (
        "mentor_options",
        school,
        college,
        q,
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
        loader.snapshot_version,
    )

    def _build() -> dict:
        index = mentor_review_service.MentorIndex.from_db(db, loader)
        mapping = mentor_review_service.build_review_mapping(db, index=index)
        results = mentor_import_service.search_mentors_merged(
            db,
            school=school,
            college=college,
            q=q,
            limit=None,
            loader=loader,
            mapping=mapping,
        )
        items: list[dict[str, Any]] = []
        for wrapped, _score in results:
            serialized = mentor_import_service.serialize_mentor_item(wrapped, mapping)
            data = serialized.get("data") or {}
            options_data = {
                "name": data.get("name"),
                "school": data.get("school"),
                "college": data.get("college"),
                "title": data.get("title"),
                "research_interests": data.get("research_interests") or [],
                "public_contact": data.get("public_contact"),
                "recruitment_info": data.get("recruitment_info"),
                "profile_source": data.get("profile_source"),
                "homepage_status": data.get("homepage_status"),
                "homepage_source": data.get("homepage_source"),
                "homepage_note": data.get("homepage_note"),
                "source": serialized.get("source"),
            }
            items.append({
                "id": serialized.get("id"),
                "mentor_id": serialized.get("mentor_id") or serialized.get("id"),
                "data": options_data,
                "review_count": serialized.get("review_count", 0),
                # deprecated 扁平别名：值与 data 同源，供旧调用方兼容
                "name": options_data["name"],
                "school": options_data["school"],
                "college": options_data["college"],
                "title": options_data["title"],
                "profile_source": options_data["profile_source"],
                "homepage_status": options_data["homepage_status"],
                "homepage_source": options_data["homepage_source"],
                "homepage_note": options_data["homepage_note"],
                "research_interests": options_data["research_interests"],
            })
        return {"items": items, "total": len(items)}

    return cached_json_response("public_knowledge", cache_key, _build)


@router.get("/mentors/match")
def match_mentor(
    db: DbSession,
    school: str | None = Query(default=None, max_length=128),
    name: str | None = Query(default=None, max_length=128),
    teacher: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
):
    """导师匹配预览 `GET /api/knowledge/mentors/match`（公开只读）。

    按“同校 + 同名 + 学院消歧”匹配导师母表，返回 matched/ambiguous/unmatched/unmatched_non_person、
    命中导师、候选列表与当前风评数量，供学生新增评价与导师卡片一键评价复用同一口径。
    """

    return mentor_review_service.match_mentor_query(
        db,
        school=school or "",
        name=name or teacher or "",
        college=college or "",
    )


@router.get("/mentors")
def list_mentors(
    db: DbSession,
    school: str | None = None,
    college: str | None = None,
    research_interest: str | None = None,
    q: str | None = None,
    mentor_id: str | None = Query(default=None, max_length=128),
    include_reviews: int = Query(default=0, ge=0, le=1),
    has_reviews: int = Query(default=0, ge=0, le=1),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """导师列表接口 `GET /api/knowledge/mentors`（公开只读，合并既有静态导师与导入导师）。

    支持学校、学院、研究兴趣、关键词与 mentor_id 精确过滤、分页；导入导师追加展示，既有静态导师永不删除。
    与知识库中心导师评价共用同一份导师母表与评价归并结果；可选 `include_reviews=1` 附加每位导师的
    `reviews`（去重后连续编号的风评1、风评2…）与 `review_count`，`has_reviews=1` 只返回至少一条风评的导师。
    关键词同时匹配导师字段与（include_reviews=1 时）去重后的评价文本，并在同一排序中返回。
    """

    loader = get_loader()
    cache_key = (
        "mentors",
        school,
        college,
        research_interest,
        q,
        mentor_id,
        include_reviews,
        has_reviews,
        limit,
        offset,
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
        loader.snapshot_version,
    )

    def _build() -> dict[str, Any]:
        index = mentor_review_service.MentorIndex.from_db(db, loader)
        mapping = mentor_review_service.build_review_mapping(db, index=index)
        results = mentor_import_service.search_mentors_merged(
            db,
            school=school,
            college=college,
            research_interests=[research_interest] if research_interest else None,
            q=q,
            mentor_id=mentor_id,
            limit=None,
            loader=loader,
            mapping=mapping,
            include_review_text=bool(include_reviews and (q or "").strip()),
        )
        if has_reviews:
            filtered = [
                (wrapped, score)
                for wrapped, score in results
                if mapping.review_count_for(str(wrapped.get("id") or "")) > 0
            ]
        else:
            filtered = results
        page_rows = filtered[offset : offset + limit]
        items = [
            mentor_import_service.serialize_mentor_item(
                wrapped,
                mapping,
                include_reviews=bool(include_reviews),
            )
            for wrapped, _score in page_rows
        ]
        payload: dict[str, Any] = {
            "items": items,
            "total": len(filtered),
            "limit": limit,
            "offset": offset,
        }
        if include_reviews:
            reviewed_count = sum(
                1 for wrapped, _score in filtered if mapping.review_count_for(str(wrapped.get("id") or "")) > 0
            )
            payload["meta"] = {
                "reviewed_mentor_count": reviewed_count,
                "unmatched_review_count": len(mapping.unmatched),
                "total_mentors": len(index.entries),
            }
        return payload

    return cached_json_response("public_knowledge", cache_key, _build)
