"""飞书开放平台只读适配服务：读取多维表格与云文档并归一为知识条目。

设计要点：
- 凭证仅从环境变量读取（`FEISHU_USER_ACCESS_TOKEN` 优先，或 `FEISHU_APP_ID`+`FEISHU_APP_SECRET` 换 tenant token），
  凭证只在内存与请求头中使用，不落库、不写日志、不出现在错误消息中；
- HTTP 客户端可注入（`client` 或 `transport`），自动化测试通过 `httpx.MockTransport` 构造替身，不访问真实飞书；
- 分页与多表拉取任一失败即整源失败，由同步编排保留旧缓存、不修改既有条目；
- 错误统一分类为 `credential_missing` / `permission_denied` / `not_found` / `network_error` / `timeout` /
  `rate_limited` / `parse_error` / `invalid_url`，并附带可重试性与中文人工处理提示。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.services import field_normalizer
from app.services.credibility import VALID_CREDIBILITIES

FEISHU_API_BASE = "https://open.feishu.cn"

# 错误码 -> (是否可重试, 人工处理提示)
ERROR_HINTS: dict[str, tuple[bool, str]] = {
    "credential_missing": (
        False,
        "尚未配置飞书访问凭证：请在服务器环境变量设置 FEISHU_APP_ID 与 FEISHU_APP_SECRET（或 FEISHU_USER_ACCESS_TOKEN）后重试",
    ),
    "permission_denied": (
        False,
        "飞书返回无权限：请确认应用/令牌已被授予该多维表格或云文档的只读权限，或在飞书开放平台完成授权后重试",
    ),
    "not_found": (False, "飞书链接或数据表不存在：请检查数据源 URL 与 table_id 是否正确"),
    "network_error": (True, "网络请求失败：请检查服务器网络连通性后重试，已有缓存数据会保留"),
    "timeout": (True, "飞书请求超时：请稍后重试，已有缓存数据会保留"),
    "rate_limited": (True, "触发飞书接口限频：请稍后重试并降低同步频率"),
    "parse_error": (False, "飞书返回内容无法解析或结构变化：请检查链接类型与接口返回，必要时手工录入条目"),
    "invalid_url": (False, "飞书数据源链接格式无法识别：请检查是否为 /base/<app_token> 或 /docx/<document_id> 链接"),
}


class FeishuError(Exception):
    """飞书适配统一异常：携带错误码、安全中文消息、可重试性与人工处理提示（不含凭证值）。"""

    def __init__(self, code: str, message: str | None = None, retryable: bool | None = None, hint: str | None = None):
        default_retryable, default_hint = ERROR_HINTS.get(code, (False, "请检查飞书数据源配置后重试"))
        self.code = code
        self.message = message or default_hint
        self.retryable = default_retryable if retryable is None else retryable
        self.hint = hint or default_hint
        super().__init__(self.message)


def parse_bitable_app_token(url: str) -> str:
    """从飞书多维表格链接解析 app_token（支持 `/base/<token>` 与 `/wiki/<token>`）。"""

    match = re.search(r"/(?:base|wiki)/([A-Za-z0-9]+)", str(url or ""))
    if not match:
        raise FeishuError("invalid_url")
    return match.group(1)


def parse_docx_document_id(url: str) -> str:
    """从飞书云文档链接解析 document_id（`/docx/<id>`）。"""

    match = re.search(r"/docx/([A-Za-z0-9]+)", str(url or ""))
    if not match:
        raise FeishuError("invalid_url")
    return match.group(1)


class FeishuService:
    """飞书只读 API 适配器；`client` 或 `transport` 可注入以便测试替身（不访问真实网络）。"""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._own_client = client is None
        if client is not None:
            self.client = client
        else:
            timeout = httpx.Timeout(
                self.settings.feishu_timeout_seconds,
                connect=self.settings.feishu_connect_timeout_seconds,
            )
            self.client = httpx.Client(timeout=timeout, transport=transport, base_url=FEISHU_API_BASE)
        self._token: str | None = None

    def close(self) -> None:
        """关闭内部创建的 HTTP 客户端（注入的客户端由调用方管理）。"""

        if self._own_client:
            self.client.close()

    def __enter__(self) -> "FeishuService":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        """构造请求头：Bearer 访问令牌仅来自内存，不写入日志或异常信息。"""

        if self._token is None:
            creds = {
                "user_access_token": (self.settings.feishu_user_access_token or "").strip(),
                "app_id": (self.settings.feishu_app_id or "").strip(),
                "app_secret": (self.settings.feishu_app_secret or "").strip(),
            }
            if creds["user_access_token"]:
                self._token = creds["user_access_token"]
            elif creds["app_id"] and creds["app_secret"]:
                self._token = self._fetch_tenant_token(creds["app_id"], creds["app_secret"])
            else:
                raise FeishuError("credential_missing")
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json; charset=utf-8"}

    def _fetch_tenant_token(self, app_id: str, app_secret: str) -> str:
        """用应用凭证换取 tenant_access_token；失败按 HTTP/业务码分类为安全错误。"""

        try:
            resp = self.client.post(
                "/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": app_secret},
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
        except httpx.TimeoutException as exc:
            raise FeishuError("timeout") from exc
        except httpx.RequestError as exc:
            raise FeishuError("network_error") from exc
        if resp.status_code >= 500:
            raise FeishuError("network_error", "飞书令牌服务暂时不可用，请稍后重试", retryable=True)
        if resp.status_code in (401, 403):
            raise FeishuError("permission_denied", "飞书应用凭证校验失败或无权限，请检查 FEISHU_APP_ID/SECRET")
        try:
            data = resp.json()
        except ValueError as exc:
            raise FeishuError("parse_error", "飞书令牌响应无法解析") from exc
        if resp.status_code != 200 or data.get("code") not in (0, None):
            raise FeishuError("permission_denied", "飞书应用凭证校验失败，请检查配置")
        token = data.get("tenant_access_token") or data.get("data", {}).get("tenant_access_token")
        if not token:
            raise FeishuError("parse_error", "飞书令牌响应缺少 tenant_access_token")
        return str(token)

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None, json_body: dict | None = None) -> dict[str, Any]:
        """执行飞书 API 请求：仅对网络错误与 5xx 做有限重试，其余按状态码/业务码分类。"""

        attempts = max(0, self.settings.feishu_max_retries) + 1
        last_error: FeishuError | None = None
        for _ in range(attempts):
            headers = self._headers()
            try:
                resp = self.client.request(method, path, params=params, json=json_body, headers=headers)
            except httpx.TimeoutException:
                last_error = FeishuError("timeout")
                continue
            except httpx.RequestError:
                last_error = FeishuError("network_error")
                continue

            # 401/403 不重试，直接要求检查权限/凭证
            if resp.status_code in (401, 403):
                raise FeishuError("permission_denied")
            if resp.status_code == 404:
                raise FeishuError("not_found")
            if resp.status_code == 429:
                raise FeishuError("rate_limited")
            if resp.status_code >= 500:
                last_error = FeishuError("network_error", "飞书服务暂时不可用（5xx），请稍后重试", retryable=True)
                continue
            if resp.status_code != 200:
                raise FeishuError("parse_error", f"飞书接口返回异常状态码 {resp.status_code}")

            try:
                data = resp.json()
            except ValueError as exc:
                raise FeishuError("parse_error", "飞书接口响应不是合法 JSON") from exc
            code = data.get("code")
            if code not in (0, None):
                message = str(data.get("msg") or "")
                lowered = message.lower()
                if "permission" in lowered or "forbidden" in lowered or "access denied" in lowered or code in (91403, 99991672):
                    raise FeishuError("permission_denied")
                if "rate" in lowered or "limit" in lowered:
                    raise FeishuError("rate_limited")
                if "not found" in lowered or "not exist" in lowered:
                    raise FeishuError("not_found")
                raise FeishuError("parse_error", f"飞书接口返回业务错误 code={code}")
            return data
        if last_error is not None:
            raise last_error
        raise FeishuError("network_error")

    def list_tables(self, app_token: str) -> list[dict[str, Any]]:
        """列出多维表格中的全部数据表（受 `FEISHU_MAX_TABLES` 上限保护，返回截断标记）。"""

        data = self._request("GET", f"/open-apis/bitable/v1/apps/{app_token}/tables", params={"page_size": 100})
        items = (data.get("data") or {}).get("items") or []
        return [item for item in items if isinstance(item, dict)]

    def list_records(self, app_token: str, table_id: str) -> list[dict[str, Any]]:
        """分页拉取单表全部记录；超过 `FEISHU_MAX_PAGES` 上限抛 `parse_error`（保存旧数据）。"""

        records: list[dict[str, Any]] = []
        page_token: str | None = None
        max_pages = max(1, self.settings.feishu_max_pages)
        for _ in range(max_pages):
            params: dict[str, Any] = {"page_size": 500}
            if page_token:
                params["page_token"] = page_token
            data = self._request(
                "GET",
                f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records",
                params=params,
            )
            payload = data.get("data") or {}
            items = payload.get("items") or []
            if not isinstance(items, list):
                raise FeishuError("parse_error", "飞书多维表格记录结构异常")
            records.extend(item for item in items if isinstance(item, dict))
            if not payload.get("has_more"):
                return records
            page_token = payload.get("page_token")
            if not page_token:
                return records
        raise FeishuError(
            "parse_error",
            f"单表分页超过上限（FEISHU_MAX_PAGES={max_pages}），已停止拉取并保留上次数据",
        )

    def fetch_bitable(self, source: Any, fetched_at: datetime | None = None) -> dict[str, Any]:
        """拉取多维表格数据源的全部表记录并归一为条目字典列表。

        返回 `{items, skipped, warnings, tables_count, truncated_tables}`；
        任一表/分页失败抛出 `FeishuError`，由同步编排保证旧缓存不被修改。
        """

        creds = {
            "user_access_token": (self.settings.feishu_user_access_token or "").strip(),
            "app_id": (self.settings.feishu_app_id or "").strip(),
            "app_secret": (self.settings.feishu_app_secret or "").strip(),
        }
        if not (creds["user_access_token"] or (creds["app_id"] and creds["app_secret"])):
            raise FeishuError("credential_missing")
        app_token = parse_bitable_app_token(getattr(source, "url", ""))
        config = getattr(source, "config", None) or {}
        table_ids = config.get("table_ids") or []
        if isinstance(table_ids, str):
            table_ids = [table_ids]
        table_ids = [str(item).strip() for item in table_ids if str(item).strip()]
        if not table_ids:
            env_table_id = (self.settings.feishu_bitable_table_id or "").strip()
            if env_table_id:
                table_ids = [env_table_id]

        warnings: list[str] = []
        truncated_tables = False
        tables: list[dict[str, Any]] = []
        if table_ids:
            tables = [{"table_id": tid, "name": ""} for tid in table_ids]
        else:
            tables = self.list_tables(app_token)
            if not tables:
                raise FeishuError("parse_error", "多维表格中未发现可同步的数据表")
            max_tables = max(1, self.settings.feishu_max_tables)
            if len(tables) > max_tables:
                warnings.append(f"数据表数量 {len(tables)} 超过上限 FEISHU_MAX_TABLES={max_tables}，已截断")
                tables = tables[:max_tables]
                truncated_tables = True

        now = fetched_at or datetime.now(timezone.utc)
        fetched_iso = now.isoformat()
        base_url = str(getattr(source, "url", "")).split("?", 1)[0]
        default_credibility = getattr(source, "default_credibility", None) or "pending_verification"
        if default_credibility not in VALID_CREDIBILITIES:
            default_credibility = "pending_verification"
        source_name = getattr(source, "name", "") or "飞书知识库"
        year_hint = getattr(source, "applicable_year", None)

        items: list[dict[str, Any]] = []
        skipped = 0
        for table in tables:
            table_id = str(table.get("table_id") or "").strip()
            table_name = str(table.get("name") or "")
            if not table_id:
                skipped += 1
                continue
            raw_records = self.list_records(app_token, table_id)
            for raw in raw_records:
                if not isinstance(raw, dict):
                    skipped += 1
                    continue
                fields = raw.get("fields")
                if not isinstance(fields, dict):
                    skipped += 1
                    continue
                record_id = raw.get("record_id") or raw.get("id")
                if record_id:
                    record_url = f"{base_url}?table={table_id}&record={record_id}"
                else:
                    record_url = str(getattr(source, "url", "")) or base_url
                entry = field_normalizer.normalize_record(
                    fields,
                    record_id=record_id,
                    source_url=record_url,
                    source_name=source_name,
                    default_credibility=default_credibility,
                    fetched_at=fetched_iso,
                    applicable_year_hint=year_hint,
                )
                # 额外保留表信息，便于控制台与页面追溯记录来自哪张表
                entry["entry_type"] = "bitable_record"
                if table_name:
                    entry["extra_fields"]["table_name"] = table_name
                entry["extra_fields"]["table_id"] = table_id
                if entry.get("field_anomalies"):
                    entry["extra_fields"]["_field_anomalies"] = entry["field_anomalies"]
                    entry["missing_fields"] = list(entry["missing_fields"])
                    if "field_anomaly" not in entry["missing_fields"]:
                        pass
                items.append(entry)

        return {
            "items": items,
            "skipped": skipped,
            "warnings": warnings,
            "tables_count": len(tables),
            "truncated_tables": truncated_tables,
        }

    def fetch_doc(self, source: Any, fetched_at: datetime | None = None) -> dict[str, Any]:
        """拉取飞书云文档纯文本内容并归一为单条 `entry_type=document` 条目。"""

        creds = {
            "user_access_token": (self.settings.feishu_user_access_token or "").strip(),
            "app_id": (self.settings.feishu_app_id or "").strip(),
            "app_secret": (self.settings.feishu_app_secret or "").strip(),
        }
        if not (creds["user_access_token"] or (creds["app_id"] and creds["app_secret"])):
            raise FeishuError("credential_missing")
        document_id = parse_docx_document_id(getattr(source, "url", ""))
        data = self._request("GET", f"/open-apis/docx/v1/documents/{document_id}/raw_content")
        payload = data.get("data") or {}
        content = payload.get("content")
        if content is None:
            # 部分版本可能返回 blocks；尽力拼装文本，结构异常时抛 parse_error
            blocks = payload.get("items") or payload.get("blocks")
            if isinstance(blocks, list):
                parts: list[str] = []
                for block in blocks:
                    if isinstance(block, dict):
                        text = field_normalizer.extract_text(block.get("text") or block)
                        if text:
                            parts.append(text)
                content = "\n".join(parts)
        if not isinstance(content, str):
            raise FeishuError("parse_error", "飞书文档内容结构无法解析，请确认文档类型与权限")
        now = fetched_at or datetime.now(timezone.utc)
        default_credibility = getattr(source, "default_credibility", None) or "pending_verification"
        entry = field_normalizer.normalize_document(
            document_id=document_id,
            title=getattr(source, "name", None) if getattr(source, "name", None) not in ("", "飞书文档") else None,
            content=content,
            source_url=str(getattr(source, "url", "")),
            source_name=getattr(source, "name", "") or "飞书文档",
            fetched_at=now.isoformat(),
            default_credibility=default_credibility,
        )
        if getattr(source, "applicable_year", None) and entry.get("applicable_year") is None:
            entry["applicable_year"] = source.applicable_year
        return {"items": [entry], "skipped": 0, "warnings": [], "tables_count": 0, "truncated_tables": False}
