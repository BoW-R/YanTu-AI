"""SQLAlchemy 引擎与会话管理（SQLite WAL + 外键 + 连接池 + 数据版本号）。"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings
from app.core.perf_settings import get_perf_settings


class Base(DeclarativeBase):
    """SQLAlchemy 声明式基类，所有 ORM 模型继承自该基类。"""

    pass


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
_engine_url: str | None = None
_session_factory_url: str | None = None
# 不可变快状态 (url, engine, session_factory)：热路径无锁读取，仅创建/切换数据库时加锁
_state: tuple[str, Engine, sessionmaker[Session]] | None = None
_db_lock = threading.Lock()

# 进程级数据版本号：任何 ORM 提交/刷新后递增，用于公开列表、评价映射与监控缓存立即失效
_data_revision = 0
_revision_lock = threading.Lock()


def get_data_revision() -> int:
    """返回当前数据版本号（无锁读取整数引用，写操作提交后递增）。"""

    return _data_revision


def bump_data_revision() -> None:
    """递增数据版本号，使依赖数据的进程内缓存立即失效。"""

    global _data_revision
    with _revision_lock:
        _data_revision += 1


@event.listens_for(Session, "after_commit")
def _bump_revision_after_commit(_session: Session) -> None:  # pragma: no cover - ORM 回调
    bump_data_revision()


def _is_memory_sqlite(url: str) -> bool:
    return url.startswith("sqlite") and (":memory:" in url or url in {"sqlite://", "sqlite:///:memory:"})


def _make_engine(url: str) -> Engine:
    """按 `DATABASE_URL` 创建引擎：SQLite 自动创建父目录、配置 WAL/busy_timeout/连接池。

    - `connect_args` 关闭线程同连接限制并设置驱动层超时；
    - 连接事件设置 `foreign_keys=ON`、文件库 `journal_mode=WAL`、`synchronous=NORMAL`、
      `busy_timeout`（可配置）与 `temp_store=MEMORY`；
    - 文件库显式使用有界连接池（默认 pool_size=10、max_overflow=20、pool_timeout=30）。
    """

    settings = get_settings()
    perf_settings = get_perf_settings()
    connect_args: dict = {}
    engine_kwargs: dict = {"future": True}
    is_sqlite = url.startswith("sqlite")
    is_memory = _is_memory_sqlite(url)
    if is_sqlite:
        connect_args = {"check_same_thread": False, "timeout": 30}
        if not is_memory:
            path_part = url.split("sqlite:///", 1)[-1]
            if path_part:
                Path(path_part).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
            engine_kwargs.update(
                pool_size=max(1, int(perf_settings.db_pool_size or 10)),
                max_overflow=max(0, int(perf_settings.db_max_overflow or 20)),
                pool_timeout=max(1.0, float(perf_settings.db_pool_timeout_seconds or 30.0)),
                pool_recycle=-1,
            )
    engine = create_engine(url, connect_args=connect_args, **engine_kwargs)

    if is_sqlite:
        busy_timeout_ms = max(0, int(perf_settings.sqlite_busy_timeout_ms or 0))

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # pragma: no cover - 驱动回调
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                if not is_memory:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    cursor.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
                    cursor.execute("PRAGMA temp_store=MEMORY")
            finally:
                cursor.close()

    return engine


def _get_state(url: str) -> tuple[str, Engine, sessionmaker[Session]]:
    """首次或数据库地址变化时加锁重建引擎与会话工厂，并释放旧引擎。"""

    global _state, _engine, _session_factory, _engine_url, _session_factory_url
    state = _state
    if state is not None and state[0] == url:
        return state
    with _db_lock:
        state = _state
        if state is not None and state[0] == url:
            return state
        old_engine = state[1] if state is not None else None
        engine = _make_engine(url)
        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
        _state = (url, engine, factory)
        _engine = engine
        _session_factory = factory
        _engine_url = url
        _session_factory_url = url
        if old_engine is not None and old_engine is not engine:
            old_engine.dispose()
        bump_data_revision()
        return _state


def get_engine() -> Engine:
    """获取全局引擎（URL 未变化时无锁快路径）；配置中的 `database_url` 变化时重建并释放旧引擎。"""

    url = get_settings().database_url
    state = _state
    if state is not None and state[0] == url:
        return state[1]
    return _get_state(url)[1]


def get_session_factory() -> sessionmaker[Session]:
    """获取会话工厂（无锁快路径；`autoflush=False`、`expire_on_commit=False`）；URL 变化时同步重建。"""

    url = get_settings().database_url
    state = _state
    if state is not None and state[0] == url:
        return state[2]
    return _get_state(url)[2]


def get_current_database_url() -> str:
    """返回当前已激活引擎的数据库地址（未初始化时回退配置值），供缓存键使用。"""

    state = _state
    if state is not None:
        return state[0]
    return get_settings().database_url


def reset_engine() -> None:
    """测试或配置变更后重置引擎与会话工厂缓存（线程安全），同时递增数据版本避免旧缓存。"""

    global _state, _engine, _session_factory, _engine_url, _session_factory_url
    with _db_lock:
        if _state is not None:
            _state[1].dispose()
        elif _engine is not None:
            _engine.dispose()
        _state = None
        _engine = None
        _session_factory = None
        _engine_url = None
        _session_factory_url = None
    bump_data_revision()


# 增量性能索引：仅新增幂等索引，不删除列、不改列类型、不改既有数据
_INDEX_STATEMENTS: dict[str, tuple[str, ...]] = {
    "knowledge_entries": (
        "CREATE INDEX IF NOT EXISTS ix_knowledge_entries_public_order "
        "ON knowledge_entries (display_status, deleted_at, fetched_at, updated_at)",
        "CREATE INDEX IF NOT EXISTS ix_knowledge_entries_type_status_year "
        "ON knowledge_entries (entry_type, display_status, applicable_year)",
        "CREATE INDEX IF NOT EXISTS ix_knowledge_entries_source_status "
        "ON knowledge_entries (source_id, display_status)",
    ),
    "curated_links": (
        "CREATE INDEX IF NOT EXISTS ix_curated_links_public_order "
        "ON curated_links (display_status, applicable_year, updated_date, updated_at)",
        "CREATE INDEX IF NOT EXISTS ix_curated_links_kind_status "
        "ON curated_links (entry_kind, display_status)",
        "CREATE INDEX IF NOT EXISTS ix_curated_links_school_status "
        "ON curated_links (school, display_status)",
        "CREATE INDEX IF NOT EXISTS ix_curated_links_mentor_status "
        "ON curated_links (mentor_id, display_status)",
    ),
    "messages": (
        "CREATE INDEX IF NOT EXISTS ix_messages_created_at ON messages (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_messages_user_created ON messages (user_id, created_at)",
    ),
    "service_runs": (
        "CREATE INDEX IF NOT EXISTS ix_service_runs_created_at ON service_runs (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_service_runs_user_created ON service_runs (user_id, created_at)",
    ),
    "student_profile": (
        "CREATE INDEX IF NOT EXISTS ix_student_profile_updated_at ON student_profile (updated_at)",
    ),
    "progress_items": (
        "CREATE INDEX IF NOT EXISTS ix_progress_items_updated_at ON progress_items (updated_at)",
        "CREATE INDEX IF NOT EXISTS ix_progress_items_user_updated ON progress_items (user_id, updated_at)",
    ),
    "users": (
        "CREATE INDEX IF NOT EXISTS ix_users_created_at ON users (created_at)",
    ),
    "audit_logs": (
        "CREATE INDEX IF NOT EXISTS ix_audit_logs_created_at ON audit_logs (created_at)",
    ),
    "sync_records": (
        "CREATE INDEX IF NOT EXISTS ix_sync_records_started_at ON sync_records (started_at)",
        "CREATE INDEX IF NOT EXISTS ix_sync_records_status ON sync_records (status)",
    ),
    "publish_records": (
        "CREATE INDEX IF NOT EXISTS ix_publish_records_status ON publish_records (status)",
    ),
}


def _parse_json_value(value: object, default: object) -> object:
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _backfill_search_shadows(engine: Engine, table_names: set[str]) -> None:
    """为旧库/批量写入的条目补齐归一检索影子列（幂等，仅处理缺失行）。"""

    from sqlalchemy import text

    from app.db.search_normalizer import curated_shadow_values, entry_search_haystack

    if "knowledge_entries" in table_names:
        select_entry = text(
            "SELECT id, title, summary, content, school, college, teacher, research_directions, "
            "assessment_result, notes, reputation, discovery_channel, source_name "
            "FROM knowledge_entries WHERE search_haystack IS NULL LIMIT 500"
        )
        update_entry = text("UPDATE knowledge_entries SET search_haystack = :search_haystack WHERE id = :id")
        while True:
            with engine.begin() as connection:
                rows = connection.execute(select_entry).mappings().all()
                if not rows:
                    break
                updates = []
                for row in rows:
                    values = dict(row)
                    values["research_directions"] = _parse_json_value(values.get("research_directions"), []) or []
                    updates.append(
                        {
                            "id": values["id"],
                            "search_haystack": entry_search_haystack(SimpleNamespace(**values)),
                        }
                    )
                connection.execute(update_entry, updates)

    if "curated_links" in table_names:
        select_curated = text(
            "SELECT id, title, url, source_name, source_note, note, tags, school, college, teacher, "
            "direction, homepage_url, public_contact, review_payload FROM curated_links "
            "WHERE school_norm IS NULL OR college_norm IS NULL OR teacher_norm IS NULL "
            "OR direction_norm IS NULL OR tags_norm IS NULL OR search_haystack IS NULL LIMIT 500"
        )
        update_curated = text(
            "UPDATE curated_links SET school_norm = :school_norm, college_norm = :college_norm, "
            "teacher_norm = :teacher_norm, direction_norm = :direction_norm, tags_norm = :tags_norm, "
            "search_haystack = :search_haystack WHERE id = :id"
        )
        while True:
            with engine.begin() as connection:
                rows = connection.execute(select_curated).mappings().all()
                if not rows:
                    break
                updates = []
                for row in rows:
                    values = dict(row)
                    values["tags"] = _parse_json_value(values.get("tags"), []) or []
                    values["review_payload"] = _parse_json_value(values.get("review_payload"), {}) or {}
                    shadows = curated_shadow_values(SimpleNamespace(**values))
                    shadows["id"] = values["id"]
                    updates.append(shadows)
                connection.execute(update_curated, updates)


def ensure_schema_columns() -> None:
    """对既有数据库做幂等启动迁移：补齐扩展列/归一检索影子列并创建性能索引，不删除或改写既有数据。

    旧版本由 `create_all` 建表不会自动追加列，因此这里通过 `inspect` 检查缺列后执行
    `ALTER TABLE`，随后幂等执行 `CREATE INDEX IF NOT EXISTS` 并回填缺失的检索影子列。
    迁移失败（例如历史数据存在重复学号）时记录不含敏感数据的中文错误并抛出，阻止半迁移状态服务请求。
    """

    from sqlalchemy import inspect, text

    engine = get_engine()
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "curated_links" in table_names:
        existing_curated = {column["name"] for column in inspector.get_columns("curated_links")}
        curated_ddl = {
            "school": "VARCHAR(128)",
            "college": "VARCHAR(128)",
            "teacher": "VARCHAR(128)",
            "direction": "VARCHAR(128)",
            "degree": "VARCHAR(64)",
            "extra_fields": "JSON DEFAULT '{}'",
            "import_batch_id": "VARCHAR(36)",
            "entry_kind": "VARCHAR(32) DEFAULT 'link'",
            "builtin_key": "VARCHAR(128)",
            "homepage_url": "VARCHAR(512)",
            "public_contact": "VARCHAR(512)",
            "manual_override": "BOOLEAN DEFAULT 0",
            "review_payload": "JSON DEFAULT '{}'",
            "mentor_id": "VARCHAR(128)",
            "school_norm": "TEXT",
            "college_norm": "TEXT",
            "teacher_norm": "TEXT",
            "direction_norm": "TEXT",
            "tags_norm": "TEXT",
            "search_haystack": "TEXT",
        }
        missing_curated = [(name, sql_type) for name, sql_type in curated_ddl.items() if name not in existing_curated]
        try:
            with engine.begin() as connection:
                for name, sql_type in missing_curated:
                    connection.execute(
                        text(f"ALTER TABLE curated_links ADD COLUMN {name} {sql_type}")
                    )
                # 无论是否补列都幂等确保 mentor_id 索引存在（兼容旧库与新建库）
                connection.execute(
                    text("CREATE INDEX IF NOT EXISTS ix_curated_links_mentor_id ON curated_links (mentor_id)")
                )
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("yantu").error("数据库启动迁移失败：curated_links 扩展列无法创建")
            raise RuntimeError("curated_links 启动迁移失败") from exc
    if "knowledge_entries" in table_names:
        existing_entries = {column["name"] for column in inspector.get_columns("knowledge_entries")}
        if "search_haystack" not in existing_entries:
            try:
                with engine.begin() as connection:
                    connection.execute(text("ALTER TABLE knowledge_entries ADD COLUMN search_haystack TEXT"))
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("yantu").error("数据库启动迁移失败：knowledge_entries.search_haystack 无法创建")
                raise RuntimeError("knowledge_entries 启动迁移失败") from exc
    if "progress_items" in table_names:
        existing_progress = {column["name"] for column in inspector.get_columns("progress_items")}
        if "checklist_state" not in existing_progress:
            try:
                with engine.begin() as connection:
                    connection.execute(
                        text("ALTER TABLE progress_items ADD COLUMN checklist_state JSON DEFAULT '{}'")
                    )
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("yantu").error("数据库启动迁移失败：progress_items.checklist_state 无法创建")
                raise RuntimeError("progress_items 启动迁移失败") from exc
    if "feedback_records" in table_names:
        existing_feedback = {column["name"] for column in inspector.get_columns("feedback_records")}
        if "images" not in existing_feedback:
            try:
                with engine.begin() as connection:
                    connection.execute(text("ALTER TABLE feedback_records ADD COLUMN images JSON DEFAULT '[]'"))
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("yantu").error("数据库启动迁移失败：feedback_records.images 无法创建")
                raise RuntimeError("feedback_records 启动迁移失败") from exc
    if "student_profile" in table_names:
        existing_columns = {column["name"] for column in inspector.get_columns("student_profile")}
        ddl_columns = {
            "student_no": "VARCHAR(32)",
            "full_name": "VARCHAR(64)",
            "created_at": "TIMESTAMP",
        }
        missing = [(name, sql_type) for name, sql_type in ddl_columns.items() if name not in existing_columns]
        try:
            with engine.begin() as connection:
                for name, sql_type in missing:
                    connection.execute(text(f"ALTER TABLE student_profile ADD COLUMN {name} {sql_type}"))
                connection.execute(
                    text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ux_student_profile_student_no "
                        "ON student_profile (student_no)"
                    )
                )
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("yantu").error(
                "数据库启动迁移失败：student_profile 学号/姓名/创建时间列或学号唯一索引无法创建，"
                "请检查是否存在重复学号后重试"
            )
            raise RuntimeError("student_profile 启动迁移失败") from exc
    # 幂等创建性能索引（仅对存在的表执行；旧库缺少可选列时跳过该索引并记录告警，不阻断启动）
    for table_name, statements in _INDEX_STATEMENTS.items():
        if table_name not in table_names:
            continue
        for statement in statements:
            try:
                with engine.begin() as connection:
                    connection.execute(text(statement))
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("yantu").warning(
                    "性能索引创建跳过（表 %s 结构不匹配）：%s", table_name, type(exc).__name__
                )
    if "knowledge_entries" in table_names or "curated_links" in table_names:
        try:
            _backfill_search_shadows(engine, table_names)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("yantu").error("数据库启动迁移失败：检索影子列回填失败")
            raise RuntimeError("检索影子列回填失败") from exc


def init_db() -> None:
    """导入全部模型并执行 `create_all` 建表与幂等列/索引迁移，应用启动生命周期中调用。"""

    from app.db import models  # noqa: F401  确保模型已注册

    Base.metadata.create_all(bind=get_engine())
    ensure_schema_columns()


def get_db() -> Generator[Session, None, None]:
    """FastAPI 数据库会话依赖：每个请求创建 Session，结束后在 finally 中关闭。"""

    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()
