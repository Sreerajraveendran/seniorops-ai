"""The signed-in user's conversations. Other users' ids always return 404."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import repo
from app.db.models import Attachment, Conversation, Message, User
from app.deps import current_user, db_session, state

if TYPE_CHECKING:
    from app.main import AppState

log = logging.getLogger("seniorops.api")
router = APIRouter(prefix="/v1/conversations", tags=["conversations"])
_background: set[asyncio.Task[None]] = set()  # keep references so cleanup tasks aren't GC'd


def attachment_out(a: Attachment) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "filename": a.filename,
        "kind": a.kind,
        "content_type": a.content_type,
        "size": a.size_bytes,
        "pages": a.pages,
        "note": a.note,
        "url": f"/v1/attachments/{a.id}/content",
    }


def conversation_out(c: Conversation) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "title": c.title,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def message_out(m: Message) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "role": m.role,
        "content": m.content,
        "tool_calls": m.tool_calls or [],
        "attachments": [attachment_out(a) for a in m.attachments],
        "created_at": m.created_at.isoformat(),
    }


class ConversationCreate(BaseModel):
    title: str = Field(default="New chat", max_length=200)


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


async def owned(db: AsyncSession, user: User, conv_id: uuid.UUID) -> Conversation:
    conv = await repo.get_conversation(db, user.id, conv_id)
    if not conv:
        raise HTTPException(404, "conversation not found")
    return conv


@router.get("")
async def list_conversations(
    limit: int = 50,
    before: datetime | None = None,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
) -> list[dict[str, Any]]:
    convs = await repo.list_conversations(db, user.id, min(max(limit, 1), 200), before)
    return [conversation_out(c) for c in convs]


@router.post("", status_code=201)
async def create_conversation(
    body: ConversationCreate, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    return conversation_out(await repo.create_conversation(db, user.id, body.title))


@router.get("/{conv_id}")
async def get_conversation(
    conv_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    conv = await repo.get_conversation_with_messages(db, user.id, conv_id)
    if not conv:
        raise HTTPException(404, "conversation not found")
    return {**conversation_out(conv), "messages": [message_out(m) for m in conv.messages]}


@router.patch("/{conv_id}")
async def rename_conversation(
    conv_id: uuid.UUID,
    body: ConversationUpdate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    conv = await owned(db, user, conv_id)
    conv.title = body.title
    await db.commit()
    return conversation_out(conv)


@router.delete("/{conv_id}")
async def delete_conversation(
    conv_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> dict[str, str]:
    conv = await owned(db, user, conv_id)
    keys = await repo.conversation_s3_keys(db, conv.id)
    await repo.delete_conversation(db, conv)
    await s.sessions.delete(str(conv_id))
    if keys and s.blobs:
        task = asyncio.create_task(_delete_blobs(s, keys))
        _background.add(task)
        task.add_done_callback(_background.discard)
    return {"status": "deleted"}


async def _delete_blobs(s: AppState, keys: list[str]) -> None:
    for key in keys:
        try:
            await s.blobs.delete(key)  # type: ignore[union-attr]
        except Exception:
            log.warning("could not delete blob", extra={"key": key})
