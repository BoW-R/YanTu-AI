"""公开知识库中心路由：外部知识条目、公开精选链接与数据源同步状态（均只读公开）。

接口清单（挂载于 `/api/knowledge`，与既有 `/api/knowledge/{meta,policies,universities,camps,mentors}` 并存）：
- `GET /api/knowledge/entries`：分页查询可见知识条目，返回归一字段、来源链接、同步时间、适用年份、可信度
  与联系方式最小必要处理结果；`meta` 提供 `stale/notice/last_sync_at/last_success_at/sources` 明确提示降级状态；
- `GET /api/knowledge/entries/{id}`：可见条目详情，隐藏/下架/不存在统一 404；
- `GET /api/knowledge/curated-links`：公开精选链接（仅 visible），含访问状态标注与核验口径；
- `GET /api/knowledge/sources/status`：数据源同步状态摘要（不含内部错误细节与凭证配置）。
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, literal, select

from app.api.deps import CurrentUser, DbSession
from app.core.perf_settings import get_perf_settings
from app.db.search_normalizer import TAG_DELIMITER
from app.db.session import get_current_database_url, get_data_revision
from app.knowledge.loader import get_loader
from app.services.runtime_config_service import get_config_revision, get_effective_settings as get_settings
from app.services.perf_cache import MISS, BoundedLRUCache, cache_enabled, cached_json_response
from app.core.errors import AppError
from app.db.models import CuratedLink, KnowledgeEntry, KnowledgeSource
from app.services import audit_service, curated_link_service, entry_service, experience_sync_service, mentor_review_service
from app.services.college_com_service import normalize_com_value

router = APIRouter(prefix="/knowledge", tags=["knowledge-hub"])


def _paginate(items: list, page: int, page_size: int, meta: dict | None = None) -> dict:
    """对完整结果列表做页码分页，返回统一 {items, total, page, page_size, meta} 结构。"""

    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "meta": meta or {},
    }


_CURATED_META_CACHE = BoundedLRUCache(max_entries=64, max_bytes=1024 * 1024)


def _has_visible_teacher_review(db) -> bool:
    """是否存在可见导师评价（结果按数据版本缓存，供决定是否构建评价映射）。"""

    cache_key = ("has_teacher_review", get_current_database_url(), get_data_revision())
    if cache_enabled():
        cached = _CURATED_META_CACHE.get(cache_key)
        if cached is not MISS:
            return bool(cached)
    found = (
        db.scalar(
            select(CuratedLink.id)
            .where(CuratedLink.entry_kind == "teacher_review", CuratedLink.display_status == "visible")
            .limit(1)
        )
        is not None
    )
    if cache_enabled():
        _CURATED_META_CACHE.set(cache_key, found, size=8, ttl=None)
    return found


def _curated_latest_updated_at(db) -> str | None:
    """全部可见精选链接的最大更新时间 ISO 字符串（按数据版本缓存）。"""

    cache_key = ("curated_latest_updated", get_current_database_url(), get_data_revision())
    if cache_enabled():
        cached = _CURATED_META_CACHE.get(cache_key)
        if cached is not MISS:
            return cached
    latest = db.scalar(select(func.max(CuratedLink.updated_at)).where(CuratedLink.display_status == "visible"))
    value = latest.isoformat() if latest else None
    if cache_enabled():
        _CURATED_META_CACHE.set(cache_key, value, size=64, ttl=None)
    return value


def _build_entries_payload(
    db,
    *,
    q: str | None,
    entry_type: str | None,
    source_id: str | None,
    year: int | None,
    page: int,
    page_size: int,
) -> dict:
    sources = db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at.asc())).all()
    meta = entry_service.build_knowledge_meta(list(sources))
    settings = get_settings()
    visibility = settings.resolved_contact_visibility
    q_norm = (q or "").strip().lower()
    pushdown = bool(get_perf_settings().query_pushdown_enabled)
    if not pushdown:
        stmt = select(KnowledgeEntry).where(
            KnowledgeEntry.display_status == "visible",
            KnowledgeEntry.deleted_at.is_(None),
        )
        if entry_type:
            stmt = stmt.where(KnowledgeEntry.entry_type == entry_type.strip())
        if source_id:
            stmt = stmt.where(KnowledgeEntry.source_id == source_id.strip())
        if year is not None:
            stmt = stmt.where(KnowledgeEntry.applicable_year == year)
        rows = db.scalars(
            stmt.order_by(KnowledgeEntry.fetched_at.desc(), KnowledgeEntry.updated_at.desc())
        ).all()
        items = []
        for row in rows:
            if q_norm and q_norm not in entry_service.entry_search_haystack(row):
                continue
            items.append(entry_service.serialize_entry(row, public=True, settings=settings, visibility=visibility))
        return _paginate(items, page, page_size, meta)
    conditions = [
        KnowledgeEntry.display_status == "visible",
        KnowledgeEntry.deleted_at.is_(None),
    ]
    if entry_type:
        conditions.append(KnowledgeEntry.entry_type == entry_type.strip())
    if source_id:
        conditions.append(KnowledgeEntry.source_id == source_id.strip())
    if year is not None:
        conditions.append(KnowledgeEntry.applicable_year == year)
    if q_norm:
        conditions.append(func.instr(func.coalesce(KnowledgeEntry.search_haystack, ""), q_norm) > 0)
    total = int(db.scalar(select(func.count()).select_from(KnowledgeEntry).where(*conditions)) or 0)
    start = (page - 1) * page_size
    rows = []
    if start < total:
        rows = db.scalars(
            select(KnowledgeEntry)
            .where(*conditions)
            .order_by(KnowledgeEntry.fetched_at.desc(), KnowledgeEntry.updated_at.desc())
            .offset(start)
            .limit(page_size)
        ).all()
    items = [entry_service.serialize_entry(row, public=True, settings=settings, visibility=visibility) for row in rows]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "meta": meta,
    }


@router.get("/entries")
def list_public_entries(
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    entry_type: str | None = Query(default=None, max_length=32),
    source_id: str | None = Query(default=None, max_length=36),
    year: int | None = Query(default=None, ge=2000, le=2100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """公开知识条目列表 `GET /api/knowledge/entries`（无需登录）。

    仅返回 `display_status=visible` 且未删除条目；关键词匹配标题/摘要/正文/学校/学院/老师/研究方向/备注/风评/了解途径；
    联系方式按 `CONTACT_VISIBILITY` 默认隐藏；`meta.stale=true` 时表示数据源最近同步失败并明确提示保留的缓存数据。
    """

    # 统一归一化查询参数用于缓存键（保留 strip/大小写语义）
    q_key = (q or "").strip().lower()
    entry_type_key = entry_type.strip() if entry_type else None
    source_id_key = source_id.strip() if source_id else None
    cache_key = (
        "entries",
        q_key,
        entry_type_key,
        source_id_key,
        year,
        page,
        page_size,
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
    )

    def _build() -> dict:
        return _build_entries_payload(
            db,
            q=q,
            entry_type=entry_type,
            source_id=source_id,
            year=year,
            page=page,
            page_size=page_size,
        )

    return cached_json_response("public_lists", cache_key, _build)


@router.get("/entries/{entry_id}")
def get_public_entry(entry_id: str, db: DbSession):
    """公开知识条目详情 `GET /api/knowledge/entries/{id}`（无需登录）。

    仅未删除且 `display_status=visible` 的条目可见；隐藏/下架/不存在统一返回 404 `entry_not_found`。
    """

    entry = db.get(KnowledgeEntry, entry_id)
    if entry is None or entry.display_status != "visible" or entry.deleted_at is not None:
        raise AppError(404, "entry_not_found", "知识条目不存在或已下架")
    sources = db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at.asc())).all()
    return {"item": entry_service.serialize_entry(entry, public=True), "meta": entry_service.build_knowledge_meta(list(sources))}


class TeacherReviewCreateInput(BaseModel):
    """学生新增导师评价请求体：导师基础信息、公开资料与风评均可补充。

    必填仅为学校、导师姓名、风评；其余导师资料字段按学生了解的公开内容选填。
    """

    school: str = Field(min_length=1, max_length=128)
    college: str = Field(default="", max_length=128)
    teacher: str = Field(min_length=1, max_length=128)
    teacher_title: str = Field(default="", max_length=64)
    direction: str = Field(default="", max_length=512)
    public_contact: str = Field(default="", max_length=256)
    profile_source: str = Field(default="", max_length=512)
    summary: str = Field(default="", max_length=500)
    lab: str = Field(default="", max_length=200)
    recruitment_info: str = Field(default="", max_length=1000)
    recent_publications: list[str] = Field(default_factory=list, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=20)
    applicable_year: int | None = Field(default=None, ge=2000, le=2100)
    reputation: str = Field(min_length=1, max_length=1000)
    mentor_id: str | None = Field(default=None, max_length=128)


@router.post("/reviews", status_code=201)
def create_student_teacher_review(payload: TeacherReviewCreateInput, user: CurrentUser, db: DbSession):
    """学生新增导师评价 `POST /api/knowledge/reviews`（需登录学生）。

    除学校、学院、导师、title、研究方向、联系方式与风评外，还支持补充公开主页、导师简介、
    实验室、近期论文、招生信息和适用年份等导师资料；提交后公开展示，来源记为“学生提交”，
    可信度保持待核验；主页仅作为未核验线索，不伪造官方核验。
    """

    link = curated_link_service.create_student_teacher_review(
        db,
        user,
        school=payload.school,
        college=payload.college,
        teacher=payload.teacher,
        teacher_title=payload.teacher_title,
        direction=payload.direction,
        public_contact=payload.public_contact,
        profile_source=payload.profile_source,
        summary=payload.summary,
        lab=payload.lab,
        recruitment_info=payload.recruitment_info,
        recent_publications=payload.recent_publications,
        tags=payload.tags,
        applicable_year=payload.applicable_year,
        reputation=payload.reputation,
        mentor_id=payload.mentor_id,
    )
    match_meta = getattr(link, "_match_meta", None) or {}
    matched_mentor = match_meta.get("mentor") if match_meta.get("status") == "matched" else None
    review_no = match_meta.get("review_no") if matched_mentor else None
    mentor_created = bool(match_meta.get("mentor_created"))
    merged_duplicate = bool(match_meta.get("merged_duplicate"))
    audit_service.write_audit(
        db,
        audit_service.ACTION_TEACHER_REVIEW_CREATE,
        actor_type="user",
        actor_id=user.id,
        actor_username=user.username,
        target_type="curated_link",
        target_id=link.id,
        detail={
            "title": link.title,
            "school": link.school,
            "teacher": link.teacher,
            "mentor_id": link.mentor_id,
            "match_status": match_meta.get("status", "unmatched"),
            "mentor_created": mentor_created,
            "merged_duplicate": merged_duplicate,
        },
    )
    db.commit()
    db.refresh(link)
    if matched_mentor and merged_duplicate and review_no:
        message = f"已匹配现有导师「{matched_mentor.get('name')}」，与已有风评内容相同，合并展示为风评{review_no}。"
    elif matched_mentor and review_no and mentor_created:
        message = f"已收录导师「{matched_mentor.get('name')}」，已新增为风评{review_no}。"
    elif matched_mentor and review_no:
        message = f"已匹配现有导师「{matched_mentor.get('name')}」，已新增为风评{review_no}。"
    else:
        message = "导师评价已提交并公开展示，感谢分享。"
    return {
        "item": curated_link_service.serialize_link(link),
        "message": message,
        "mentor_id": link.mentor_id,
        "match_status": match_meta.get("status", "unmatched"),
        "review_no": review_no,
        "matched_mentor": matched_mentor,
        "mentor_created": mentor_created,
        "review_id": link.id,
        "merged_duplicate": merged_duplicate,
    }


@router.get("/curated-links")
@router.get("/reviews")
def list_public_curated_links(
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    year: int | None = Query(default=None, ge=2000, le=2100),
    tag: str | None = Query(default=None, max_length=64),
    school: str | None = Query(default=None, max_length=128),
    teacher: str | None = Query(default=None, max_length=128),
    direction: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
    entry_kind: str | None = Query(default=None, max_length=32),
    unmatched: int = Query(default=0, ge=0, le=1),
    match_status: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """公开评价列表 `GET /api/knowledge/curated-links`（兼容路径）与 `/api/knowledge/reviews`（无需登录）。

    仅返回 `display_status=visible` 的评价/链接；支持关键词/适用年份/标签/学校/导师/方向/评价类型过滤。
    过滤/计数/分页下推到 SQL（基于归一影子列），仅序列化当前页；响应按数据/配置/知识快照版本缓存。
    """

    has_review = _has_visible_teacher_review(db)
    loader_version = get_loader().snapshot_version if has_review else None
    cache_key = (
        "curated_links",
        q,
        year,
        tag,
        school,
        teacher,
        direction,
        college,
        entry_kind,
        unmatched,
        match_status,
        page,
        page_size,
        get_current_database_url(),
        get_data_revision(),
        get_config_revision(),
        loader_version,
        curated_link_service.seed_file_cache_token(),
        curated_link_service.review_entries_cache_token(),
    )

    def _build() -> dict:
        tag_norm = mentor_review_service.normalize_review_text(tag)
        pushdown = bool(get_perf_settings().query_pushdown_enabled)
        match_status_norm = (match_status or "").strip().lower()
        # 未匹配/匹配状态筛选依赖评价映射解析结果，或关闭下推/标签含分隔符时回退既有 Python 过滤路径
        use_legacy = (
            bool(unmatched)
            or bool(match_status_norm)
            or not pushdown
            or (bool(tag_norm) and TAG_DELIMITER in tag_norm)
        )
        if use_legacy:
            return _build_curated_legacy(
                db,
                q=q,
                year=year,
                tag=tag,
                school=school,
                teacher=teacher,
                direction=direction,
                college=college,
                entry_kind=entry_kind,
                unmatched=unmatched,
                match_status=match_status,
                page=page,
                page_size=page_size,
            )
        school_norm = mentor_review_service.normalize_college(school)
        teacher_norm = mentor_review_service.normalize_text(teacher)
        direction_norm = mentor_review_service.normalize_text(direction)
        college_norm = mentor_review_service.normalize_college(college)
        entry_kind_norm = (entry_kind or "").strip()
        q_tokens = mentor_review_service.tokenize_mentor_query(q)
        conditions = [CuratedLink.display_status == "visible"]
        if year is not None:
            conditions.append(CuratedLink.applicable_year == year)
        if entry_kind_norm:
            conditions.append(func.coalesce(CuratedLink.entry_kind, "link") == entry_kind_norm)
        if tag_norm:
            tag_expr = (
                literal(TAG_DELIMITER)
                .op("||")(func.coalesce(CuratedLink.tags_norm, ""))
                .op("||")(literal(TAG_DELIMITER))
            )
            conditions.append(func.instr(tag_expr, TAG_DELIMITER + tag_norm + TAG_DELIMITER) > 0)
        if school_norm:
            conditions.append(func.instr(func.coalesce(CuratedLink.school_norm, ""), school_norm) > 0)
        if college_norm:
            conditions.append(func.instr(func.coalesce(CuratedLink.college_norm, ""), college_norm) > 0)
        if teacher_norm:
            conditions.append(func.instr(func.coalesce(CuratedLink.teacher_norm, ""), teacher_norm) > 0)
        if direction_norm:
            conditions.append(func.instr(func.coalesce(CuratedLink.direction_norm, ""), direction_norm) > 0)
        for token in q_tokens:
            conditions.append(func.instr(func.coalesce(CuratedLink.search_haystack, ""), token) > 0)
        review_mapping = mentor_review_service.build_review_mapping(db) if _has_visible_teacher_review(db) else None
        total = int(db.scalar(select(func.count()).select_from(CuratedLink).where(*conditions)) or 0)
        start = (page - 1) * page_size
        rows = []
        if start < total:
            rows = list(
                db.scalars(
                    select(CuratedLink)
                    .where(*conditions)
                    .order_by(
                        CuratedLink.applicable_year.desc(),
                        CuratedLink.updated_date.desc(),
                        CuratedLink.updated_at.desc(),
                    )
                    .offset(start)
                    .limit(page_size)
                ).all()
            )
        items: list[dict] = []
        for row in rows:
            item = curated_link_service.serialize_link(row)
            if (getattr(row, "entry_kind", None) or "link") == "teacher_review":
                resolved = review_mapping.resolved.get(row.id) if review_mapping is not None else None
                effective_mentor_id = resolved.get("mentor_id") if resolved else getattr(row, "mentor_id", None)
                item["mentor_id"] = effective_mentor_id
                item["match_status"] = (
                    resolved.get("status") if resolved else ("matched" if effective_mentor_id else "unmatched")
                )
            items.append(item)
        meta = curated_link_service.seed_meta()
        sync_info = curated_link_service.review_sync_info()
        meta["builtin_version"] = sync_info.get("updated_at")
        meta["builtin_total"] = sync_info.get("total")
        meta["unmatched_review_count"] = len(review_mapping.unmatched) if review_mapping is not None else 0
        meta["filtered_unmatched_count"] = _count_filtered_unmatched(db, conditions, review_mapping)
        meta["last_updated_at"] = _curated_latest_updated_at(db)
        meta["total"] = total
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "meta": meta,
        }

    return cached_json_response("public_lists", cache_key, _build)


def _count_filtered_unmatched(db, conditions: list, review_mapping) -> int:
    """统计当前过滤条件下未匹配导师的可见导师评价条数（与既有 meta 语义一致）。"""

    if review_mapping is None or not review_mapping.unmatched:
        return 0
    unmatched_ids = [row.id for row in review_mapping.unmatched]
    teacher_cond = func.coalesce(CuratedLink.entry_kind, "link") == "teacher_review"
    if len(unmatched_ids) <= 500:
        return int(
            db.scalar(
                select(func.count())
                .select_from(CuratedLink)
                .where(*conditions, teacher_cond, CuratedLink.id.in_(unmatched_ids))
            )
            or 0
        )
    filtered_ids = set(db.scalars(select(CuratedLink.id).where(*conditions, teacher_cond)).all())
    return sum(1 for item in unmatched_ids if item in filtered_ids)


def _build_curated_legacy(
    db,
    *,
    q: str | None,
    year: int | None,
    tag: str | None,
    school: str | None,
    teacher: str | None,
    direction: str | None,
    college: str | None,
    entry_kind: str | None,
    unmatched: int,
    match_status: str | None,
    page: int,
    page_size: int,
) -> dict:
    """既有 Python 过滤路径（用于未匹配/匹配状态筛选与关闭下推时的语义回退）。"""

    rows = list(
        db.scalars(
            select(CuratedLink)
            .where(CuratedLink.display_status == "visible")
            .order_by(CuratedLink.applicable_year.desc(), CuratedLink.updated_date.desc(), CuratedLink.updated_at.desc())
        ).all()
    )
    if unmatched:
        rows = sorted(
            rows,
            key=lambda row: (
                row.updated_at.isoformat() if getattr(row, "updated_at", None) else "",
                str(row.id),
            ),
            reverse=True,
        )
    q_tokens = mentor_review_service.tokenize_mentor_query(q)
    tag_norm = mentor_review_service.normalize_review_text(tag)
    school_norm = mentor_review_service.normalize_college(school)
    teacher_norm = mentor_review_service.normalize_text(teacher)
    direction_norm = mentor_review_service.normalize_text(direction)
    college_norm = mentor_review_service.normalize_college(college)
    entry_kind_norm = (entry_kind or "").strip()
    match_status_norm = (match_status or "").strip().lower()
    review_mapping = mentor_review_service.build_review_mapping(db) if _has_visible_teacher_review(db) else None
    items: list[dict] = []
    filtered_unmatched_count = 0
    for row in rows:
        if year is not None and row.applicable_year != year:
            continue
        if entry_kind_norm and (getattr(row, "entry_kind", None) or "link") != entry_kind_norm:
            continue
        if tag_norm and tag_norm not in [mentor_review_service.normalize_review_text(t) for t in (row.tags or [])]:
            continue
        if school_norm and school_norm not in mentor_review_service.normalize_college(getattr(row, "school", "")):
            continue
        if college_norm and college_norm not in mentor_review_service.normalize_college(getattr(row, "college", "")):
            continue
        if teacher_norm and teacher_norm not in mentor_review_service.normalize_text(getattr(row, "teacher", "")):
            continue
        if direction_norm and direction_norm not in mentor_review_service.normalize_text(getattr(row, "direction", "")):
            continue
        resolved = review_mapping.resolved.get(row.id) if review_mapping is not None else None
        effective_mentor_id = resolved.get("mentor_id") if resolved else getattr(row, "mentor_id", None)
        is_teacher_review = (getattr(row, "entry_kind", None) or "link") == "teacher_review"
        if (unmatched or match_status_norm) and not is_teacher_review:
            continue
        if unmatched or match_status_norm == "unmatched":
            if not effective_mentor_id and is_teacher_review:
                pass
            elif match_status_norm in {"unmatched", "unmatched_non_person", "ambiguous"} or unmatched:
                if effective_mentor_id:
                    continue
        elif match_status_norm == "matched":
            if not effective_mentor_id:
                continue
        if q_tokens:
            haystack = mentor_review_service.normalize_review_text(
                " ".join(
                    [
                        row.title or "",
                        row.url or "",
                        row.source_name or "",
                        row.source_note or "",
                        row.note or "",
                        getattr(row, "school", "") or "",
                        getattr(row, "college", "") or "",
                        getattr(row, "teacher", "") or "",
                        getattr(row, "direction", "") or "",
                        getattr(row, "homepage_url", "") or "",
                        getattr(row, "public_contact", "") or "",
                        " ".join(row.tags or []),
                        str(getattr(row, "review_payload", None) or ""),
                    ]
                )
            )
            if not all(token in haystack for token in q_tokens):
                continue
        if is_teacher_review and not effective_mentor_id:
            filtered_unmatched_count += 1
        item = curated_link_service.serialize_link(row)
        if is_teacher_review:
            item["mentor_id"] = effective_mentor_id
            item["match_status"] = resolved.get("status") if resolved else ("matched" if effective_mentor_id else "unmatched")
        items.append(item)
    meta = curated_link_service.seed_meta()
    sync_info = curated_link_service.review_sync_info()
    meta["builtin_version"] = sync_info.get("updated_at")
    meta["builtin_total"] = sync_info.get("total")
    meta["unmatched_review_count"] = len(review_mapping.unmatched) if review_mapping is not None else 0
    meta["filtered_unmatched_count"] = filtered_unmatched_count
    meta["last_updated_at"] = _curated_latest_updated_at(db)
    meta["total"] = len(items)
    return _paginate(items, page, page_size, meta)


def _department_com_rows(db) -> list[CuratedLink]:
    """读取全部可见院校评价行（仅 entry_kind=department_com，按更新日期稳定倒序）。"""

    return list(
        db.scalars(
            select(CuratedLink)
            .where(
                CuratedLink.entry_kind == "department_com",
                CuratedLink.display_status == "visible",
            )
            .order_by(CuratedLink.applicable_year.desc(), CuratedLink.updated_date.desc(), CuratedLink.updated_at.desc())
        ).all()
    )


def _department_haystack(row: CuratedLink) -> str:
    payload = curated_link_service.public_review_payload("department_com", getattr(row, "review_payload", None))
    return " ".join(
        [
            row.title or "",
            row.source_name or "",
            row.note or "",
            getattr(row, "school", "") or "",
            getattr(row, "college", "") or "",
            str(payload.get("强弱com") or ""),
            " ".join(row.tags or []),
        ]
    ).lower()


@router.get("/department-reviews/facets")
def department_review_facets(db: DbSession, q: str | None = Query(default=None, max_length=200)):
    """院校评价两级目录 `GET /api/knowledge/department-reviews/facets`（公开只读）。

    仅统计 `entry_kind=department_com` 且可见的既有 152 条数据，返回“学校 → 学院”两级目录与强弱 com 取值。
    """

    q_norm = (q or "").strip().lower()
    cache_key = (
        "department_facets",
        q_norm,
        get_current_database_url(),
        get_data_revision(),
        curated_link_service.review_entries_cache_token(),
    )

    def _build() -> dict:
        rows = _department_com_rows(db)
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            if q_norm and q_norm not in _department_haystack(row):
                continue
            school = str(getattr(row, "school", "") or "").strip()
            college = str(getattr(row, "college", "") or "").strip()
            if not school or not college:
                continue
            payload = curated_link_service.public_review_payload("department_com", getattr(row, "review_payload", None))
            com_value = str(payload.get("强弱com") or "").strip()
            school_entry = grouped.setdefault(school, {"school": school, "total": 0, "colleges": {}, "_order": len(grouped)})
            school_entry["total"] += 1
            college_entry = school_entry["colleges"].setdefault(
                college,
                {"college": college, "total": 0, "com_values": [], "com_types": [], "_order": len(school_entry["colleges"])},
            )
            college_entry["total"] += 1
            if com_value and com_value not in college_entry["com_values"]:
                college_entry["com_values"].append(com_value)
            com_type_value = normalize_com_value(com_value)["com_type"]
            if com_type_value not in college_entry["com_types"]:
                college_entry["com_types"].append(com_type_value)
        schools = []
        for school_entry in sorted(grouped.values(), key=lambda item: (-item["total"], item["school"])):
            colleges = sorted(school_entry["colleges"].values(), key=lambda item: (item["college"]))
            schools.append(
                {
                    "school": school_entry["school"],
                    "total": school_entry["total"],
                    "colleges": [
                        {
                            "college": item["college"],
                            "total": item["total"],
                            "com_values": item["com_values"],
                            "com_types": item.get("com_types") or [],
                        }
                        for item in colleges
                    ],
                }
            )
        return {
            "total": sum(item["total"] for item in schools),
            "school_count": len(schools),
            "schools": schools,
        }

    return cached_json_response("public_lists", cache_key, _build)


@router.get("/department-reviews")
def list_department_reviews(
    db: DbSession,
    school: str | None = Query(default=None, max_length=128),
    college: str | None = Query(default=None, max_length=128),
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """院校评价列表 `GET /api/knowledge/department-reviews`（公开只读，按学校→学院两级筛选）。

    强制只返回 `entry_kind=department_com` 的可见数据，每条完整包含学校、院系、强弱 com 与备注。
    """

    q_norm = (q or "").strip().lower()
    school_norm = (school or "").strip().lower()
    college_norm = (college or "").strip().lower()
    cache_key = (
        "department_reviews",
        q_norm,
        school_norm,
        college_norm,
        page,
        page_size,
        get_current_database_url(),
        get_data_revision(),
        curated_link_service.review_entries_cache_token(),
    )

    def _build() -> dict:
        rows = _department_com_rows(db)
        items: list[dict[str, Any]] = []
        last_updated = None
        for row in rows:
            if school_norm and (getattr(row, "school", "") or "").strip().lower() != school_norm:
                continue
            if college_norm and (getattr(row, "college", "") or "").strip().lower() != college_norm:
                continue
            if q_norm and q_norm not in _department_haystack(row):
                continue
            if row.updated_at and (last_updated is None or row.updated_at > last_updated):
                last_updated = row.updated_at
            serialized = curated_link_service.serialize_link(row)
            payload = serialized.get("review_payload") if isinstance(serialized.get("review_payload"), dict) else {}
            normalized_com = normalize_com_value(payload.get("强弱com"))
            serialized["com_type"] = normalized_com["com_type"]
            serialized["com_raw"] = normalized_com["com_raw"]
            items.append(serialized)
        sync_info = curated_link_service.review_sync_info()
        meta = {
            "module": "department_reviews",
            "module_label": "院校评价",
            "total": len(items),
            "school": school,
            "college": college,
            "q": q,
            "builtin_version": sync_info.get("updated_at"),
            "builtin_total": sync_info.get("total"),
            "last_updated_at": last_updated.isoformat() if last_updated else None,
            "notice": "院校评价展示既有院校强弱 com 信息与备注，仅供择校参考，请以目标院校官方通知为准。",
        }
        return _paginate(items, page, page_size, meta)

    return cached_json_response("public_lists", cache_key, _build)


def _load_experience_links() -> list[dict]:
    """读取知识库中心第三组“经验分享”外链数据集，并只返回非保研信息网外部链接。"""

    return experience_sync_service.public_experience_items()


@router.get("/experience-links")
def list_experience_links(
    q: str | None = Query(default=None, max_length=200),
    tag: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """知识库中心第三组条目：经验分享的具体外部原文/延伸链接（公开只读，不返回保研信息网站内入口）。"""

    keyword = (q or "").strip().lower()
    tag_norm = (tag or "").strip().lower()
    cache_key = (
        "experience_links",
        keyword,
        tag_norm,
        page,
        page_size,
        experience_sync_service.experience_cache_token(),
        get_config_revision(),
    )

    def _build() -> dict:
        items = _load_experience_links()
        if tag_norm:
            items = [
                item for item in items
                if any(tag_norm in str(tag_value).lower() for tag_value in (item.get("tags") or []))
            ]
        if keyword:
            items = [
                item for item in items
                if keyword in " ".join([
                    str(item.get("title") or ""),
                    str(item.get("summary") or ""),
                    str(item.get("source_name") or ""),
                    str(item.get("source_host") or ""),
                    str(item.get("link_label") or ""),
                    str(item.get("source_article_title") or ""),
                    " ".join(str(tag_value) for tag_value in (item.get("tags") or [])),
                ]).lower()
            ]
        dataset = experience_sync_service.read_experience_dataset()
        stats = dataset.get("stats") if isinstance(dataset.get("stats"), dict) else {}
        public_stats = {
            key: stats.get(key)
            for key in ("articles_scanned", "articles_with_external_links", "links_published")
            if key in stats
        }
        meta = {
            "module": "experience_links",
            "total": len(items),
            "updated_at": dataset.get("updated_at"),
            "collected_at": dataset.get("collected_at"),
            "discovered_via": "保研信息网",
            "stats": public_stats,
            "notice": "经验分享卡片展示从保研信息网公开文章正文中提取的非保研信息网外部链接；无外链文章不展示。",
        }
        return _paginate(items, page, page_size, meta)

    return cached_json_response("public_lists", cache_key, _build)


@router.get("/policy-links")
def list_public_suda_policy_links(
    db: DbSession,
    q: str | None = Query(default=None, max_length=200),
    college: str | None = Query(default=None, max_length=128),
    year: int | None = Query(default=None, ge=2000, le=2100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """苏大政策咨询链接 `GET /api/knowledge/policy-links`：展示由旧精选链接迁移的苏大公开链接。"""

    rows = db.scalars(
        select(KnowledgeEntry)
        .where(
            KnowledgeEntry.entry_type == "suda_policy_link",
            KnowledgeEntry.display_status == "visible",
            KnowledgeEntry.deleted_at.is_(None),
        )
        .order_by(KnowledgeEntry.applicable_year.desc(), KnowledgeEntry.updated_at.desc())
    ).all()
    q_norm = (q or "").strip().lower()
    college_norm = (college or "").strip().lower()
    items: list[dict] = []
    for row in rows:
        if year is not None and row.applicable_year != year:
            continue
        if college_norm and college_norm not in (row.college or "").lower():
            continue
        if q_norm:
            haystack = " ".join([row.title or "", row.summary or "", row.college or "", row.source_name or "", " ".join(row.tags or [])]).lower()
            if q_norm not in haystack:
                continue
        items.append(entry_service.serialize_entry(row, public=True))
    return _paginate(items, page, page_size, {"module": "suda_policy_links", "total": len(items)})


@router.get("/sources/status")
def list_public_source_status(db: DbSession):
    """公开数据源同步状态 `GET /api/knowledge/sources/status`（无需登录）。

    仅返回来源名称、类型、URL、展示状态、最近同步/成功时间、状态与明确提示；
    不返回凭证配置、环境变量名或内部错误堆栈。
    """

    sources = db.scalars(
        select(KnowledgeSource).where(KnowledgeSource.display_status == "visible").order_by(KnowledgeSource.created_at.asc())
    ).all()
    payload = [entry_service.serialize_source_public(source) for source in sources]
    meta = entry_service.build_knowledge_meta(list(sources))
    return {"items": payload, "total": len(payload), "meta": meta}
