"""统一对话与会话管理路由。"""
from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.deps import DbSession, ProfileRequiredUser
from app.core.errors import AppError
from app.db.models import Conversation, Message
from app.schemas import ChatRequest, ConversationUpdate
from app.services.chat_service import handle_chat

router = APIRouter(tags=["chat"])


def _iso(dt):
    """将 datetime 转为 ISO 字符串，空值返回 None。"""

    return dt.isoformat() if dt else None


def _get_owned_conversation(db: DbSession, user_id: str, conversation_id: str) -> Conversation:
    """按 `conversation_id` 读取会话并校验归属：不存在或属于其他用户时统一抛出 404 `conversation_not_found`，

    避免泄露他人会话是否存在。
    """

    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise AppError(404, "conversation_not_found", "未找到该会话")
    return conv


@router.post("/chat")
async def chat(payload: ChatRequest, user: ProfileRequiredUser, db: DbSession):
    """统一对话接口 `POST /api/chat`（需登录）。


    请求体 `ChatRequest{conversation_id?, mode, message, filters?, context?}`；
    不传 `conversation_id` 时新建会话，传入他人会话返回 404；空消息返回 422 `empty_message`。
    返回 `{conversation_id, user_message, assistant_message, meta}`，由 `chat_service.handle_chat` 完成检索、提示词拼装、模型调用/降级与落库。
    """

    return await handle_chat(
        db,
        user,
        conversation_id=payload.conversation_id,
        mode=payload.mode,
        message=payload.message,
        filters=payload.filters,
        context=payload.context,
    )


@router.get("/conversations")
def list_conversations(
    user: ProfileRequiredUser,
    db: DbSession,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """会话列表接口 `GET /api/conversations`（需登录，支持 `limit`/`offset` 分页）。


    仅返回当前用户会话，按 `updated_at` 倒序；响应 `{items, total}`，每项含 id/title/mode/时间。
    """

    total = db.scalar(select(func.count()).select_from(Conversation).where(Conversation.user_id == user.id)) or 0
    rows = db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        {
            "id": row.id,
            "title": row.title,
            "mode": row.mode,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }
        for row in rows
    ]
    return {"items": items, "total": total}


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: str,
    user: ProfileRequiredUser,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """会话消息列表接口 `GET /api/conversations/{conversation_id}/messages`（需登录，仅当前用户）。


    先做归属校验（跨用户 404），按创建时间升序返回 `{conversation_id, title, mode, items, total}`；
    每条消息含 role/content/mode/citations/credibility_flags/meta/created_at。
    """

    conversation = _get_owned_conversation(db, user.id, conversation_id)
    total = db.scalar(
        select(func.count())
        .select_from(Message)
        .where(Message.conversation_id == conversation.id, Message.user_id == user.id)
    ) or 0
    rows = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id, Message.user_id == user.id)
        .order_by(Message.created_at.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        {
            "id": row.id,
            "role": row.role,
            "content": row.content,
            "mode": row.mode,
            "citations": row.citations or [],
            "credibility_flags": row.credibility_flags or [],
            "meta": row.meta or {},
            "actions": (row.meta or {}).get("actions") or [],
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]
    return {
        "conversation_id": conversation.id,
        "title": conversation.title,
        "mode": conversation.mode,
        "items": items,
        "total": total,
    }


@router.patch("/conversations/{conversation_id}")
def update_conversation(conversation_id: str, payload: ConversationUpdate, user: ProfileRequiredUser, db: DbSession):
    """重命名会话接口 `PATCH /api/conversations/{conversation_id}`（需登录，仅当前用户）。


    请求体 `ConversationUpdate{title}`，去除首尾空白后保存；跨用户返回 404；返回更新后的会话摘要。
    """

    conversation = _get_owned_conversation(db, user.id, conversation_id)
    conversation.title = payload.title.strip()
    db.commit()
    db.refresh(conversation)
    return {
        "id": conversation.id,
        "title": conversation.title,
        "mode": conversation.mode,
        "created_at": _iso(conversation.created_at),
        "updated_at": _iso(conversation.updated_at),
    }


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user: ProfileRequiredUser, db: DbSession):
    """删除会话接口 `DELETE /api/conversations/{conversation_id}`（需登录，仅当前用户）。


    跨用户返回 404；级联删除该会话消息，成功返回 `{deleted: true, id}`。
    """

    conversation = _get_owned_conversation(db, user.id, conversation_id)
    db.delete(conversation)
    db.commit()
    return {"deleted": True, "id": conversation_id}
