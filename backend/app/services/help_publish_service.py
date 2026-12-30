"""定位求助发布服务（目标站点 `https://vote.axi404.top/profile`）。

接入方式判定依据（执行阶段 2026-12-17 只读探测，记录于 docs/SELF_TEST.md）：
- `GET /profile` 返回 307 重定向到站点首页 `/`；首页为 Next.js 页面，显示“领取新 Hash（新用户）/输入已有 Hash 登录”，
  需要用户身份 Hash 才能进入表单；
- 前端脚本仅使用 `/api/auth/register` 与 `/api/auth/login` 两个身份接口；`POST /api/auth/login`（空请求体）返回
  400 `{"error":"请输入 Hash"}`；`OPTIONS /api/auth/login` 返回 204；
- 未发现无需身份即可发布定位求助内容的公开接口，且登录依赖用户 Hash 身份。因此默认采用 `manual` 人工跳转模式：
  系统不自动提交任何内容，只提供预览、确认、跳转入口、操作指引与人工回执记录。

流程：
1. `create_draft`：保存草稿并返回发布前预览（含敏感信息提醒、目标站点、模式、指引与免责声明），不发起外部请求；
2. `confirm_draft`：用户显式确认后，manual 模式置 `manual_pending` 并明确“未自动提交”；api 模式（仅在管理员
   已核实并配置 VOTE_SITE_API_URL 时启用）尝试提交，成功置 `succeeded`，失败置 `failed` 且保留内容供重试/转人工；
3. `record_receipt`：manual 模式下用户人工发布完成后补录外部链接/回执，状态转 `recorded_manual`，绝不宣称自动成功。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.runtime_config_service import get_effective_settings as get_settings
from app.core.errors import AppError
from app.db.models import PublishRecord, User, utcnow
from app.services import contact_service
from app.services.credential_service import redact_sensitive, safe_public_url, validate_external_url

logger = logging.getLogger("yantu.help_publish")

# 只读探测结论（不含任何凭证；供公开接口、文档与测试引用）
PROBED_AT = "2026-12-17"
CAPABILITY_EVIDENCE_SUMMARY = (
    "2026-12-17 只读探测：GET https://vote.axi404.top/profile 返回 307 重定向至站点首页；"
    "首页为 Next.js 页面，显示“领取新 Hash（新用户）/输入已有 Hash 登录”，需用户 Hash 身份进入；"
    "前端脚本仅调用 /api/auth/register 与 /api/auth/login 身份接口，POST /api/auth/login（空请求体）返回 400“请输入 Hash”；"
    "未发现无需身份即可发布定位求助内容的公开接口。故默认采用人工跳转模式，不自动提交。"
)

INSTRUCTIONS: list[str] = [
    "复制下方待发布内容（标题、正文、可选备注），点击“打开目标站点”在新窗口进入 https://vote.axi404.top/profile。",
    "若站点要求登录：首次使用可点击“领取新 Hash（新用户）”并妥善保存你的 Hash；已有 Hash 可直接输入登录。",
    "进入发布/投稿页面后，将内容粘贴到对应表单并人工检查，按目标站点要求确认提交。",
    "提交完成后返回本页面，在发布记录中填写目标站点生成的外部链接或回执编号，并标记为“已人工发布”。",
]

DISCLAIMER = "请勿在待发布内容中填写身份证号、完整手机号、住址等敏感个人信息。"

STATUS_LABELS: dict[str, str] = {
    "draft": "草稿预览待确认",
    "manual_pending": "待人工发布（未自动提交）",
    "submitted": "提交中",
    "succeeded": "发布成功（自动提交）",
    "failed": "发布失败",
    "recorded_manual": "已记录人工回执（未自动提交）",
}

MODE_LABELS: dict[str, str] = {
    "api": "公开接口提交",
    "manual_redirect": "人工跳转",
}


class ExternalSubmitError(Exception):
    """外部发布接口调用异常：携带错误码、可重试性与脱敏中文消息。"""

    def __init__(self, code: str, message: str, retryable: bool = False):
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)


def resolve_mode(settings: Settings | None = None) -> dict[str, Any]:
    """解析当前定位求助接入模式，并给出回退/配置提示（不假设存在未核实接口）。

    规则：
    - `VOTE_SITE_URL` 为空：`disabled`，接口提示需配置站点地址；
    - 配置模式为 `api`/`auto` 且提供了 http/https 的 `VOTE_SITE_API_URL`：`api`（需管理员已按探测结论核实接口）；
    - 其余（包括 `manual`、`api` 但未配置 API 地址）：`manual`，并返回明确 notice 说明回退原因。
    """

    settings = settings or get_settings()
    site_url = (settings.vote_site_url or "").strip()
    if not site_url:
        return {"mode": "disabled", "auto_submit": False, "notice": "定位求助站点暂未开放，请稍后重试。"}
    requested = (settings.vote_site_mode or "manual").strip().lower()
    api_url = (settings.vote_site_api_url or "").strip()
    if requested in {"api", "auto"} and api_url.startswith(("http://", "https://")):
        token = (settings.vote_site_api_token or "").strip()
        if token and not api_url.lower().startswith("https://"):
            notice = "当前以人工跳转方式发布。"
            return {"mode": "manual", "auto_submit": False, "notice": notice}
        return {"mode": "api", "auto_submit": True, "notice": None}
    notice = None
    if requested in {"api", "auto"}:
        notice = "当前以人工跳转方式发布。"
    return {"mode": "manual", "auto_submit": False, "notice": notice}


SITE_TRANSFER_NOTICE = "站点登录、注册与发布在客户端内转接的目标网页完成。"
SITE_DEGRADED_NOTICE = "如页内无法加载，请在新标签打开或复制站点地址完成操作。"


def site_info(settings: Settings | None = None) -> dict[str, Any]:
    """公开站点信息接口的响应体：包含模式、历史探测记录、指引与“未自动提交”声明。

    本轮返工后新增可选转接字段（`transfer_only`、`transfer`、`degraded_notice`、`evidence_status`），
    既有字段与值保持不变以兼容既有调用与测试；本函数不发起任何外部网络请求。
    """

    settings = settings or get_settings()
    resolved = resolve_mode(settings)
    mode = resolved["mode"]
    auto_submit = bool(resolved["auto_submit"])
    site_url = (settings.vote_site_url or "").strip()
    return {
        "site_url": settings.vote_site_url,
        "mode": mode,
        "auto_submit": auto_submit,
        "probed_at": PROBED_AT,
        "capability_evidence_summary": CAPABILITY_EVIDENCE_SUMMARY,
        "instructions": INSTRUCTIONS,
        "disclaimer": DISCLAIMER,
        "notice": resolved["notice"],
        "evidence_status": "historical_snapshot",
        "transfer_only": True,
        "degraded_notice": SITE_DEGRADED_NOTICE,
        "transfer": {
            "target_url": site_url,
            "notice": SITE_TRANSFER_NOTICE,
            "fallback_actions": ["retry", "open_in_new_tab", "copy_link"],
        },
    }


def content_summary(text: str, length: int = 80) -> str:
    """生成发布内容摘要（去除换行并截断），用于记录列表与审计展示。"""

    compact = " ".join(str(text or "").split())
    return compact[:length] + ("…" if len(compact) > length else "")


def serialize_record(
    record: PublishRecord,
    *,
    include_content: bool = False,
    publisher: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """序列化发布记录：不返回未脱敏的 contact_note；`include_content` 仅在详情中返回完整正文。

    字段包含时间、内容摘要、模式、状态、外部链接/回执与说明，满足发布记录留存要求；
    `publisher` 为运营控制台附带的学生账号信息（用户名/学号/姓名/站点 Hash 状态）。
    """

    data = {
        "id": record.id,
        "user_id": record.user_id,
        "publisher": publisher,
        "created_by_admin_id": record.created_by_admin_id,
        "title": record.title,
        "content_summary": content_summary(record.content),
        "contact_note_masked": contact_service.mask_text(record.contact_note) if record.contact_note else None,
        "target_site_url": record.target_site_url,
        "mode": record.mode,
        "mode_label": MODE_LABELS.get(record.mode, record.mode),
        "auto_submit": record.mode == "api",
        "status": record.status,
        "status_label": STATUS_LABELS.get(record.status, record.status),
        "external_url": safe_public_url(record.external_url),
        "receipt_code": record.receipt_code,
        "result_message": record.result_message,
        "error_code": record.error_code,
        "retryable": record.retryable,
        "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "completed_at": record.completed_at.isoformat() if record.completed_at else None,
        "user_receipt_at": record.user_receipt_at.isoformat() if record.user_receipt_at else None,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }
    if include_content:
        data["content"] = record.content
    return data


def build_preview(record: PublishRecord) -> dict[str, Any]:
    """构造发布前预览内容：待发布标题/正文、敏感信息提醒、模式、指引与免责声明。"""

    settings = get_settings()
    resolved = resolve_mode(settings)
    warnings = contact_service.contains_sensitive(
        " ".join(filter(None, [record.title, record.content, record.contact_note]))
    )
    sensitive_warnings: list[str] = []
    if warnings:
        sensitive_warnings.append(
            "检测到待发布内容中可能包含" + "、".join(warnings) + "，请确认已获得本人同意或删除后再发布"
        )
    if record.contact_note:
        sensitive_warnings.append("备注字段可能包含个人联系方式，公开页面仅按最小必要原则脱敏展示")
    return {
        "record_id": record.id,
        "title": record.title,
        "content": record.content,
        "content_summary": content_summary(record.content),
        "contact_note_masked": contact_service.mask_text(record.contact_note) if record.contact_note else None,
        "sensitive_warnings": sensitive_warnings,
        "target_site_url": record.target_site_url,
        "mode": "api" if record.mode == "api" else "manual",
        "record_mode": record.mode,
        "auto_submit": record.mode == "api",
        "requires_confirmation": True,
        "instructions": INSTRUCTIONS,
        "disclaimer": DISCLAIMER,
        "notice": resolved.get("notice"),
        "status": record.status,
        "status_label": STATUS_LABELS.get(record.status, record.status),
    }


def create_draft(
    db: Session,
    user: User,
    *,
    title: str,
    content: str,
    contact_note: str | None = None,
    settings: Settings | None = None,
) -> tuple[PublishRecord, dict[str, Any]]:
    """创建定位求助草稿并返回预览；此步骤不发起任何外部请求，也不代表已发布。"""

    settings = settings or get_settings()
    resolved = resolve_mode(settings)
    if resolved["mode"] == "disabled":
        raise AppError(400, "site_not_configured", "定位求助站点未配置，请联系管理员设置 VOTE_SITE_URL")
    clean_title = title.strip()
    clean_content = content.strip()
    if not clean_title or not clean_content:
        raise AppError(422, "validation_error", "标题与正文均不能为空")
    record = PublishRecord(
        user_id=user.id,
        title=clean_title[:160],
        content=clean_content[:4000],
        contact_note=(contact_note or "").strip()[:500] or None,
        target_site_url=settings.vote_site_url,
        mode="api" if resolved["mode"] == "api" else "manual_redirect",
        status="draft",
        result_message="内容预览已生成，尚未提交到目标站点，请确认后再继续",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record, build_preview(record)


def post_external(
    api_url: str, payload: dict[str, Any], token: str | None, timeout: float, client: httpx.Client | None = None
) -> dict[str, Any]:
    """向已核实的公开发布接口提交内容（仅在 api 模式调用；测试通过 monkeypatch 或 MockTransport 替身）。

    参数：`api_url` 发布接口地址；`payload` 待发布内容；`token` 可选 Bearer 令牌（来自环境变量）；
    返回接口响应 JSON（用于提取外部链接与回执）；任何失败抛出 `ExternalSubmitError`。
    """

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    own = client is None
    http_client = client or httpx.Client(timeout=timeout)
    try:
        resp = http_client.post(api_url, json=payload, headers=headers)
        if resp.status_code in (401, 403):
            raise ExternalSubmitError("permission_denied", "目标站点拒绝访问（无权限或令牌失效）", retryable=False)
        if resp.status_code == 429:
            raise ExternalSubmitError("rate_limited", "目标站点限频，请稍后重试", retryable=True)
        if resp.status_code >= 500:
            raise ExternalSubmitError("upstream_error", "目标站点暂时不可用，请稍后重试或改用人工跳转", retryable=True)
        if resp.status_code >= 400:
            raise ExternalSubmitError("rejected", f"目标站点拒绝提交（HTTP {resp.status_code}）", retryable=False)
        try:
            data = resp.json()
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {"raw": data}
    except httpx.TimeoutException as exc:
        raise ExternalSubmitError("timeout", "目标站点请求超时，请重试或改用人工跳转", retryable=True) from exc
    except httpx.RequestError as exc:
        raise ExternalSubmitError("network_error", "无法连接目标站点，请稍后重试或改用人工跳转", retryable=True) from exc
    finally:
        if own:
            http_client.close()


def _extract_external_ref(data: dict[str, Any], fallback_url: str | None = None) -> tuple[str | None, str | None]:
    """从外部接口响应中提取合法外部链接与回执编号；响应未包含合法链接时返回 None，不伪造发布链接。"""

    del fallback_url  # 保留参数兼容旧调用，但不再用接口地址冒充外部发布链接
    nested = data.get("data") if isinstance(data.get("data"), dict) else {}
    url_keys = ("url", "link", "external_url", "post_url")
    id_keys = ("id", "receipt_code", "post_id", "receipt")
    external_url = None
    for source in (data, nested):
        for key in url_keys:
            value = source.get(key)
            if isinstance(value, str):
                try:
                    external_url = validate_external_url(value)
                except AppError:
                    external_url = None
                if external_url:
                    break
        if external_url:
            break
    receipt_code = None
    for source in (data, nested):
        for key in id_keys:
            value = source.get(key)
            if value not in (None, ""):
                receipt_code = str(value)[:128]
                break
        if receipt_code:
            break
    return external_url, receipt_code


def confirm_draft(
    db: Session,
    user: User,
    record_id: str,
    *,
    confirm: bool,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """确认发布草稿：必须显式 `confirm=true`；人工模式只生成跳转指引（不自动提交），api 模式才调用外部接口。

    返回发布结果反馈字典（含状态、外部链接/回执或人工跳转指引与“未自动提交”说明）。
    """

    settings = settings or get_settings()
    record = db.get(PublishRecord, record_id)
    if record is None or record.user_id != user.id:
        raise AppError(404, "publish_record_not_found", "发布记录不存在")
    if not confirm:
        raise AppError(422, "confirmation_required", "请先确认预览内容后再继续（confirm 必须为 true）")
    if record.status != "draft":
        raise AppError(409, "already_confirmed", "该发布草稿已确认处理，不能重复确认")
    now = utcnow()
    record.confirmed_at = now
    if record.mode != "api":
        # 人工跳转模式：绝不发起外部请求，也绝不标记为 succeeded
        record.status = "manual_pending"
        record.external_url = record.target_site_url
        record.result_message = (
            "未自动提交：本平台仅生成跳转入口与待发布内容，请打开目标站点按操作指引人工完成发布，"
            "完成后在发布记录中填写外部链接或回执编号"
        )
        record.completed_at = None
        db.commit()
        db.refresh(record)
        return {
            "record": serialize_record(record, include_content=True),
            "result": "manual_redirect",
            "auto_submitted": False,
            "notice": "未自动提交，需在目标站点人工完成",
            "instructions": INSTRUCTIONS,
            "disclaimer": DISCLAIMER,
            "target_site_url": record.target_site_url,
            "copy_content": {"title": record.title, "content": record.content},
        }

    # API 模式：仅在管理员已配置并核实公开接口时调用；失败不抛 5xx，保留草稿内容供重试/转人工
    api_url = (settings.vote_site_api_url or "").strip()
    if (
        not api_url.startswith(("http://", "https://"))
        or ((settings.vote_site_api_token or "").strip() and not api_url.lower().startswith("https://"))
    ):
        record.status = "failed"
        record.error_code = "api_not_configured"
        record.retryable = True
        record.result_message = "自动提交失败：未配置已核实的发布接口（VOTE_SITE_API_URL），可改用人工跳转并记录回执"
        db.commit()
        db.refresh(record)
        return {
            "record": serialize_record(record, include_content=True),
            "result": "failed",
            "auto_submitted": False,
            "notice": "自动提交未完成，可重试或参考人工操作指引",
            "instructions": INSTRUCTIONS,
            "disclaimer": DISCLAIMER,
            "target_site_url": record.target_site_url,
        }
    payload = {
        "title": record.title,
        "content": record.content,
        "contact_note": record.contact_note,
        "source": "yantu",
        "idempotency_key": record.id,
    }
    try:
        data = post_external(
            api_url, payload, settings.vote_site_api_token or None, settings.vote_site_timeout_seconds
        )
        external_url, receipt_code = _extract_external_ref(data)
        record.status = "succeeded"
        record.external_url = external_url
        record.receipt_code = receipt_code
        record.result_message = "已通过公开接口提交到目标站点"
        record.error_code = None
        record.retryable = False
        record.completed_at = now
    except ExternalSubmitError as exc:
        record.status = "failed"
        record.error_code = exc.code
        record.retryable = exc.retryable
        record.result_message = redact_sensitive(f"自动提交失败：{exc.message}；原始内容已保留，可重试或改用人工跳转")
        record.completed_at = None
    except Exception as exc:  # noqa: BLE001
        logger.error("定位求助接口提交异常: %s: %s", type(exc).__name__, redact_sensitive(str(exc)))
        record.status = "failed"
        record.error_code = "unexpected_error"
        record.retryable = True
        record.result_message = "自动提交失败：发生未知错误，原始内容已保留，可重试或改用人工跳转"
        record.completed_at = None
    db.commit()
    db.refresh(record)
    return {
        "record": serialize_record(record, include_content=True),
        "result": record.status,
        "auto_submitted": record.status == "succeeded",
        "notice": "已自动提交" if record.status == "succeeded" else "自动提交未成功，可重试或参考人工操作指引",
        "instructions": INSTRUCTIONS,
        "disclaimer": DISCLAIMER,
        "target_site_url": record.target_site_url,
    }


def record_receipt(
    db: Session,
    user: User,
    record_id: str,
    *,
    external_url: str | None = None,
    receipt_code: str | None = None,
    note: str | None = None,
) -> PublishRecord:
    """记录人工发布回执：仅本人、仅 manual_redirect 模式、状态为 manual_pending/failed 时允许。

    将状态置为 `recorded_manual` 并记录回执时间；不宣称系统自动发布成功。
    """

    record = db.get(PublishRecord, record_id)
    if record is None or record.user_id != user.id:
        raise AppError(404, "publish_record_not_found", "发布记录不存在")
    if record.mode != "manual_redirect":
        raise AppError(400, "invalid_mode", "仅人工跳转模式的记录可补录人工回执")
    if record.status not in {"manual_pending", "failed"}:
        raise AppError(409, "invalid_state", "当前状态不允许补录人工回执")
    clean_url = validate_external_url(external_url, "external_url") if external_url else None
    clean_code = (receipt_code or "").strip()[:128] or None
    clean_note = (note or "").strip()[:500] or None
    if not (clean_url or clean_code or clean_note):
        raise AppError(422, "validation_error", "请至少填写外部链接、回执编号或备注之一")
    now = utcnow()
    if clean_url:
        record.external_url = clean_url
    if clean_code:
        record.receipt_code = clean_code
    record.status = "recorded_manual"
    record.user_receipt_at = now
    record.completed_at = now
    extra = "；".join(filter(None, [f"回执备注：{clean_note}" if clean_note else None]))
    record.result_message = (
        "已记录人工发布回执（本平台未自动提交）" + (f"；{extra}" if extra else "")
    )
    db.commit()
    db.refresh(record)
    return record


def apply_admin_update(record: PublishRecord, payload: dict[str, Any], admin_id: str | None = None) -> PublishRecord:
    """管理员补充/修正发布记录（外部链接、回执编号、结果说明或人工标记 recorded_manual）。

    仅允许在人工模式或已有记录上补充真实回执信息；不会虚构自动发布成功。
    """

    if "external_url" in payload:
        value = payload.get("external_url")
        record.external_url = validate_external_url(value, "external_url") if value else None
    if "receipt_code" in payload:
        record.receipt_code = (str(payload.get("receipt_code") or "").strip()[:128]) or None
    if "result_message" in payload:
        record.result_message = redact_sensitive(str(payload.get("result_message") or "").strip()[:1000])
    if payload.get("mark_recorded_manual"):
        if record.mode != "manual_redirect":
            raise AppError(400, "invalid_mode", "仅人工跳转模式的记录可标记为已记录人工回执")
        if record.status not in {"manual_pending", "failed", "recorded_manual"}:
            raise AppError(409, "invalid_state", "当前状态不允许标记为已记录人工回执")
        record.status = "recorded_manual"
        record.user_receipt_at = record.user_receipt_at or utcnow()
        record.completed_at = record.completed_at or utcnow()
        if not record.result_message:
            record.result_message = "管理员已记录人工发布回执（本平台未自动提交）"
    record.updated_at = utcnow()
    return record
