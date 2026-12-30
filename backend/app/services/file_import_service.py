"""运营控制台知识条目信息文件导入服务（CSV / XLSX）。

支持的流程：管理员上传 CSV 或 XLSX 信息文件，在服务器端解析、
复用 `field_normalizer` 归一中文列名并写入 `knowledge_entries`。同一来源下相同的
记录内容会生成稳定 `external_id`，因此重复导入可更新或跳过已有条目。

安全约束：
- 单文件不超过 10MB、单次最多 5000 行；
- 联系方式仅入库，不进入日志/审计/错误摘要；
- 审计只记录文件名、计数与模式，不记录行内容；
- 不联网、不保存上传原文件。
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import KnowledgeEntry, KnowledgeSource, utcnow
from app.services import audit_service, contact_service, credential_service, field_normalizer
from app.services.credibility import VALID_CREDIBILITIES
from app.schemas import _validate_free_dict, _validate_string_list

logger = logging.getLogger("yantu.file_import")

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 5000
SUPPORTED_EXTENSIONS = {".csv", ".xlsx"}

_TITLE_HEADERS = {field_normalizer.normalize_header(v) for v in ("标题", "主题", "title")}
_SUMMARY_HEADERS = {field_normalizer.normalize_header(v) for v in ("摘要", "简介", "summary")}
_CONTENT_HEADERS = {field_normalizer.normalize_header(v) for v in ("正文", "内容", "详细内容", "content")}
_RECORD_ID_HEADERS = {
    field_normalizer.normalize_header(v) for v in ("记录ID", "记录编号", "record_id", "recordid")
}
# 知识条目信息文件导出时附带的来源/时间/状态列：导入时单行值优先于表单统一默认值
_PER_ROW_SOURCE_NAME_HEADERS = {field_normalizer.normalize_header(v) for v in ("来源名称", "来源", "source_name")}
_PER_ROW_SOURCE_URL_HEADERS = {field_normalizer.normalize_header(v) for v in ("来源链接", "来源URL", "source_url")}


@dataclass
class ParsedImportRow:
    """文件中的一行原始记录及其特殊展示字段。"""

    row_number: int
    sheet: str | None
    fields: dict[str, Any]
    record_id: str | None = None
    title: str | None = None
    summary: str | None = None
    content: str | None = None


def _cell_text(value: Any) -> str:
    """将 CSV/Excel 单元格值转为可归一文本。"""

    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat(timespec="seconds")
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode_csv(data: bytes) -> str:
    """优先 UTF-8 BOM，兼容 Excel 导出的 GB18030 中文 CSV。"""

    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AppError(422, "invalid_file_encoding", "CSV 编码无法识别，请使用 UTF-8 或 GB18030 导出")


def _detect_delimiter(text: str) -> str:
    """根据首行分隔符判断 CSV 使用逗号、制表符还是分号。"""

    first_line = next((line for line in text.splitlines() if line.strip()), "")
    if "\t" in first_line and first_line.count("\t") >= first_line.count(","):
        return "\t"
    if ";" in first_line and first_line.count(";") > first_line.count(","):
        return ";"
    return ","


def _unique_headers(raw_headers: list[str], width: int) -> list[str]:
    """补齐空表头并处理重复列名，避免字典覆盖。"""

    headers: list[str] = []
    seen: dict[str, int] = {}
    for index in range(max(width, len(raw_headers))):
        base = (raw_headers[index] if index < len(raw_headers) else "").strip() or f"列{index + 1}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        headers.append(base if count == 1 else f"{base}({count})")
    return headers


def _make_parsed_row(
    *, sheet: str | None, row_number: int, headers: list[str], values: list[str]
) -> ParsedImportRow:
    """将一行值按表头构造成字段映射，并提取标题/摘要/正文/记录 ID。"""

    width = max(len(headers), len(values))
    unique_headers = _unique_headers(headers, width)
    fields: dict[str, Any] = {}
    record_id: str | None = None
    title: str | None = None
    summary: str | None = None
    content: str | None = None
    semantic: dict[str, str] = {}

    for index in range(width):
        key = unique_headers[index]
        value = _cell_text(values[index] if index < len(values) else "")
        fields[key] = value
        normalized = field_normalizer.normalize_header(key)
        if value:
            matched = field_normalizer.match_field(key)
            if matched in {"school", "college", "teacher"} and matched not in semantic:
                semantic[matched] = value
            if record_id is None and normalized in _RECORD_ID_HEADERS:
                record_id = value[:128]
            elif title is None and normalized in _TITLE_HEADERS:
                title = value
            elif summary is None and normalized in _SUMMARY_HEADERS:
                summary = value
            elif content is None and normalized in _CONTENT_HEADERS:
                content = value

    if record_id is None:
        identity_parts: list[str] = []
        if title:
            identity_parts.append(f"title={title.strip()}")
        for key in ("school", "college", "teacher"):
            if semantic.get(key):
                identity_parts.append(f"{key}={semantic[key].strip()}")
        # 仅学校/学院而无标题或老师时容易碰撞，回退到内容哈希
        if not title and not semantic.get("teacher"):
            identity_parts = []
        if identity_parts:
            digest = hashlib.sha1("|".join(identity_parts).encode("utf-8")).hexdigest()[:32]
            record_id = f"import:{digest}"

    return ParsedImportRow(
        row_number=row_number,
        sheet=sheet,
        fields=fields,
        record_id=record_id,
        title=title,
        summary=summary,
        content=content,
    )


def _parse_csv(data: bytes) -> list[ParsedImportRow]:
    """解析 CSV，跳过空行，首条非空行为表头。"""

    text = _decode_csv(data)
    reader = csv.reader(io.StringIO(text), delimiter=_detect_delimiter(text))
    headers: list[str] | None = None
    rows: list[ParsedImportRow] = []

    for physical_row, raw in enumerate(reader, start=1):
        values = [_cell_text(cell) for cell in raw]
        if not any(value for value in values):
            continue
        if headers is None:
            headers = values
            continue
        if len(rows) >= MAX_IMPORT_ROWS:
            raise AppError(422, "too_many_rows", f"单次最多导入 {MAX_IMPORT_ROWS} 行数据")
        rows.append(_make_parsed_row(sheet=None, row_number=physical_row, headers=headers, values=values))

    if headers is None:
        raise AppError(422, "empty_file", "文件为空或不包含表头")
    if not rows:
        raise AppError(422, "empty_file", "文件中没有可导入的数据行")
    return rows


def _parse_xlsx(data: bytes) -> list[ParsedImportRow]:
    """解析 XLSX 的所有工作表；每张表的第一条非空行为表头。"""

    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - 依赖已固定到 requirements.txt
        raise AppError(500, "excel_parser_missing", "服务器未安装 Excel 解析组件，请重新构建后端镜像") from exc

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise AppError(422, "invalid_xlsx", "无法解析 XLSX 文件，请确认文件未损坏且为有效 Excel 工作簿") from exc

    rows: list[ParsedImportRow] = []
    try:
        for worksheet in workbook.worksheets:
            headers: list[str] | None = None
            for physical_row, raw in enumerate(worksheet.iter_rows(values_only=True), start=1):
                values = [_cell_text(cell) for cell in raw]
                if not any(value for value in values):
                    continue
                if headers is None:
                    headers = values
                    continue
                if len(rows) >= MAX_IMPORT_ROWS:
                    raise AppError(422, "too_many_rows", f"单次最多导入 {MAX_IMPORT_ROWS} 行数据")
                rows.append(_make_parsed_row(sheet=worksheet.title, row_number=physical_row, headers=headers, values=values))
    finally:
        workbook.close()

    if not rows:
        raise AppError(422, "empty_file", "文件中没有可导入的数据行")
    return rows


def _parse_import_file(filename: str, data: bytes) -> list[ParsedImportRow]:
    """按扩展名分发解析并校验基础限制。"""

    if not data:
        raise AppError(422, "empty_file", "上传文件为空")
    if len(data) > MAX_IMPORT_BYTES:
        raise AppError(413, "file_too_large", "上传文件不能超过 10MB")
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        return _parse_csv(data)
    if suffix == ".xlsx":
        return _parse_xlsx(data)
    raise AppError(422, "unsupported_file_type", "仅支持导入 CSV 或 XLSX 文件")


def _normalized_entry(
    row: ParsedImportRow,
    *,
    filename: str,
    source_name: str,
    source_url: str | None,
    default_credibility: str,
    applicable_year_hint: int | None,
    row_source_name: str | None = None,
    row_source_url: str | None = None,
) -> dict[str, Any]:
    """复用字段归一化服务，并补齐标题/摘要/正文与导入溯源标记。"""

    filtered_fields = {
        key: value for key, value in (row.fields or {}).items()
        if field_normalizer.normalize_header(str(key))
        not in (_PER_ROW_SOURCE_NAME_HEADERS | _PER_ROW_SOURCE_URL_HEADERS)
    }
    normalized = field_normalizer.normalize_record(
        filtered_fields,
        record_id=row.record_id,
        source_url=row_source_url or source_url,
        source_name=row_source_name or source_name,
        default_credibility=default_credibility,
        fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        applicable_year_hint=applicable_year_hint,
    )
    if row.title:
        normalized["title"] = (contact_service.mask_text(row.title) or row.title)[:256]
    if row.summary:
        normalized["summary"] = (contact_service.mask_text(row.summary) or row.summary)[:2000]
    elif row.content and not normalized.get("summary"):
        normalized["summary"] = (contact_service.mask_text(row.content) or row.content)[:300]
    if row.content:
        normalized["content"] = (contact_service.mask_text(row.content) or row.content)[:20000]

    extra = dict(normalized.get("extra_fields") or {})
    # 下划线开头的内部溯源键不会出现在公开/管理接口响应中
    extra["_import_file"] = filename
    if row.sheet:
        extra["_import_sheet"] = row.sheet
    extra["_import_row"] = row.row_number
    normalized["extra_fields"] = extra
    return normalized


def _entry_values(normalized: dict[str, Any]) -> dict[str, Any]:
    """提取可写入 KnowledgeEntry 的归一字段。"""

    keys = (
        "entry_type",
        "title",
        "summary",
        "content",
        "school",
        "college",
        "teacher",
        "research_directions",
        "assessment_result",
        "contact_info",
        "notes",
        "reputation",
        "discovery_channel",
        "extra_fields",
        "missing_fields",
        "source_url",
        "source_name",
        "applicable_year",
        "source_updated_at",
        "credibility",
        "confidence_note",
        "tags",
    )
    values = {key: normalized.get(key) for key in keys}
    limits = {
        "school": 128,
        "college": 128,
        "teacher": 128,
        "discovery_channel": 256,
        "source_name": 128,
        "source_url": 512,
        "source_updated_at": 64,
        "assessment_result": 20_000,
        "notes": 20_000,
        "reputation": 20_000,
        "confidence_note": 20_000,
    }
    for key, limit in limits.items():
        value = values.get(key)
        if isinstance(value, str) and len(value) > limit:
            values[key] = value[:limit]
    for key in ("research_directions", "tags"):
        items = values.get(key) or []
        values[key] = [str(item)[:128] for item in items[:50]]
    _validate_string_list(values["research_directions"], "research_directions")
    _validate_string_list(values["tags"], "tags")
    _validate_free_dict(values["extra_fields"], "extra_fields")
    return values


def _get_or_create_import_source(
    db: Session,
    *,
    source_name: str,
    source_url: str | None,
    default_credibility: str,
    applicable_year: int | None,
) -> KnowledgeSource:
    """复用同名手工导入源，不存在则创建；不覆盖管理源配置。"""

    source = db.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.source_type == "manual",
            KnowledgeSource.name == source_name,
        )
    )
    if source is None:
        source = KnowledgeSource(
            name=source_name,
            source_type="manual",
            url=(source_url or "")[:512],
            config={},
            credential_env_keys=[],
            enabled=True,
            display_status="visible",
            sync_enabled=False,
            interval_minutes=1440,
            default_credibility=default_credibility,
            applicable_year=applicable_year,
        )
        db.add(source)
        db.flush()
    else:
        if source_url:
            source.url = source_url[:512]
        source.default_credibility = default_credibility
        if applicable_year is not None:
            source.applicable_year = applicable_year
    return source


def import_knowledge_file(
    db: Session,
    *,
    filename: str,
    data: bytes,
    source_name: str,
    source_url: str,
    applicable_year: str,
    default_credibility: str,
    mode: str,
    actor_id: str,
    actor_username: str,
) -> dict[str, Any]:
    """解析并导入文件，返回创建/更新/跳过/失败计数与有限错误详情。"""

    safe_filename = Path(filename or "upload").name[:255]
    if default_credibility not in VALID_CREDIBILITIES:
        raise AppError(422, "invalid_credibility", "默认可信度取值不合法")
    if mode not in {"upsert", "skip"}:
        raise AppError(422, "invalid_mode", "重复数据处理方式仅支持 upsert 或 skip")

    normalized_source_name = (source_name or "知识条目导入").strip()[:128] or "知识条目导入"
    validated_url: str | None = None
    if (source_url or "").strip():
        validated_url = credential_service.validate_external_url(source_url.strip(), "source_url")[:512]

    year_hint: int | None = None
    if (applicable_year or "").strip():
        year_hint = field_normalizer.parse_year(applicable_year)
        if year_hint is None or not 2000 <= year_hint <= 2100:
            raise AppError(422, "invalid_year", "统一适用年份需为 2000-2100 的整数年份")

    parsed_rows = _parse_import_file(safe_filename, data)
    source_cache: dict[tuple[str, str], KnowledgeSource] = {}

    def resolve_source(row_source_name: str | None, row_source_url: str | None) -> KnowledgeSource:
        name = (row_source_name or normalized_source_name).strip()[:128] or normalized_source_name
        url_value = row_source_url or validated_url
        key = (name, url_value or "")
        if key not in source_cache:
            source_cache[key] = _get_or_create_import_source(
                db,
                source_name=name,
                source_url=url_value,
                default_credibility=default_credibility,
                applicable_year=year_hint,
            )
        return source_cache[key]

    default_source = resolve_source(None, None)
    created = updated = skipped = failed = 0
    errors: list[dict[str, Any]] = []
    now = utcnow()

    for parsed in parsed_rows:
        try:
            normalized_fields = {
                re.sub(r"\s+", "", str(key)).lower(): str(value).strip()
                for key, value in (parsed.fields or {}).items()
                if str(value).strip()
            }
            row_source_name = next((normalized_fields[k] for k in normalized_fields if k in _PER_ROW_SOURCE_NAME_HEADERS), None)
            raw_row_url = next((normalized_fields[k] for k in normalized_fields if k in _PER_ROW_SOURCE_URL_HEADERS), None)
            row_source_url: str | None = None
            if raw_row_url:
                try:
                    row_source_url = credential_service.validate_external_url(raw_row_url, "source_url")[:512]
                except AppError:
                    row_source_url = None
            source = resolve_source(row_source_name, row_source_url)
            normalized = _normalized_entry(
                parsed,
                filename=safe_filename,
                source_name=source.name,
                source_url=source.url or None,
                default_credibility=default_credibility,
                applicable_year_hint=year_hint,
                row_source_name=source.name,
                row_source_url=row_source_url or source.url or None,
            )
            values = _entry_values(normalized)
            # 导出文件携带“记录ID”时直接沿用原 external_id，实现同一条目的编辑回写
            external_id = str(normalized.get("external_id") or "")[:128]
            existing = db.scalar(
                select(KnowledgeEntry).where(
                    KnowledgeEntry.source_id == source.id,
                    KnowledgeEntry.external_id == external_id,
                )
            )
            if existing is None and external_id:
                # 导出文件再导入：手工/历史条目可能原先没有 source_id，按记录ID回写同一条目
                existing = db.scalar(
                    select(KnowledgeEntry).where(
                        KnowledgeEntry.external_id == external_id,
                        KnowledgeEntry.deleted_at.is_(None),
                    )
                )
            if existing is not None:
                if mode == "skip":
                    skipped += 1
                    continue
                existing.source_id = source.id
                for key, value in values.items():
                    setattr(existing, key, value)
                existing.fetched_at = now
                existing.updated_at = now
                updated += 1
            else:
                entry = KnowledgeEntry(
                    source_id=source.id,
                    external_id=external_id,
                    **values,
                    fetched_at=now,
                    display_status="visible",
                )
                db.add(entry)
                created += 1
        except Exception as exc:  # noqa: BLE001 - 单行失败不中断整批导入
            logger.exception("导入文件第 %s 行失败: %s", parsed.row_number, type(exc).__name__)
            failed += 1
            if len(errors) < 50:
                message = contact_service.mask_text(str(exc)) or type(exc).__name__
                errors.append(
                    {
                        "row": parsed.row_number,
                        "sheet": parsed.sheet,
                        "message": message[:200],
                    }
                )

    source.last_sync_at = now
    source.updated_at = now
    if created + updated + skipped > 0:
        source.last_success_at = now
        source.last_sync_status = "success"
        source.last_error_code = None
        source.last_error_message = None
        source.last_error_retryable = False
    else:
        source.last_sync_status = "failed"
        source.last_error_code = "import_failed"
        source.last_error_message = "文件中的记录均未能导入，请检查表格内容"
        source.last_error_retryable = True

    audit_service.write_audit(
        db,
        audit_service.ACTION_ENTRY_IMPORT,
        actor_type="admin",
        actor_id=actor_id,
        actor_username=actor_username,
        target_type="knowledge_source",
        target_id=source.id,
        detail={
            "filename": safe_filename,
            "source_name": normalized_source_name,
            "mode": mode,
            "total_rows": len(parsed_rows),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
        },
    )
    db.commit()
    db.refresh(source)

    return {
        "source_id": default_source.id,
        "source_name": default_source.name,
        "filename": safe_filename,
        "total_rows": len(parsed_rows),
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
    }
