"""Query helpers. Every read of user data is filtered by user_id."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Attachment, Conversation, Message, User, utcnow

# --------------------------------------------------------------------------- users


async def get_user(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await db.get(User, user_id)


async def get_user_by_sub(db: AsyncSession, google_sub: str) -> User | None:
    return (await db.execute(select(User).where(User.google_sub == google_sub))).scalar_one_or_none()


async def bump_token_version(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(update(User).where(User.id == user_id).values(token_version=User.token_version + 1))
    await db.commit()


# --------------------------------------------------------------------------- conversations


async def list_conversations(
    db: AsyncSession, user_id: uuid.UUID, limit: int = 50, before: datetime | None = None
) -> list[Conversation]:
    q = select(Conversation).where(Conversation.user_id == user_id)
    if before:
        q = q.where(Conversation.updated_at < before)
    q = q.order_by(Conversation.updated_at.desc()).limit(limit)
    return list((await db.execute(q)).scalars())


async def get_conversation(db: AsyncSession, user_id: uuid.UUID, conv_id: uuid.UUID) -> Conversation | None:
    q = select(Conversation).where(Conversation.id == conv_id, Conversation.user_id == user_id)
    return (await db.execute(q)).scalar_one_or_none()


async def get_conversation_with_messages(
    db: AsyncSession, user_id: uuid.UUID, conv_id: uuid.UUID
) -> Conversation | None:
    q = (
        select(Conversation)
        .where(Conversation.id == conv_id, Conversation.user_id == user_id)
        .options(selectinload(Conversation.messages).selectinload(Message.attachments))
    )
    return (await db.execute(q)).scalar_one_or_none()


async def create_conversation(db: AsyncSession, user_id: uuid.UUID, title: str) -> Conversation:
    conv = Conversation(user_id=user_id, title=title[:200] or "New chat")
    db.add(conv)
    await db.commit()
    return conv


# --------------------------------------------------------------------------- messages


async def add_message(
    db: AsyncSession, conv: Conversation, role: str, content: str, **fields: object
) -> Message:
    msg = Message(conversation_id=conv.id, role=role, content=content, **fields)
    db.add(msg)
    conv.updated_at = utcnow()
    await db.commit()
    return msg


async def recent_messages(db: AsyncSession, conv_id: uuid.UUID, limit: int) -> list[Message]:
    q = (
        select(Message)
        .where(Message.conversation_id == conv_id, Message.role.in_(["user", "assistant"]))
        .options(selectinload(Message.attachments))
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    return list(reversed(list((await db.execute(q)).scalars())))


async def count_user_messages_today(db: AsyncSession, user_id: uuid.UUID) -> int:
    since = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    q = (
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id, Message.role == "user", Message.created_at >= since)
    )
    return int((await db.execute(q)).scalar_one())


# --------------------------------------------------------------------------- attachments


async def get_attachment(db: AsyncSession, user_id: uuid.UUID, att_id: uuid.UUID) -> Attachment | None:
    q = select(Attachment).where(Attachment.id == att_id, Attachment.user_id == user_id)
    return (await db.execute(q)).scalar_one_or_none()


async def unlinked_attachments(
    db: AsyncSession, user_id: uuid.UUID, ids: list[uuid.UUID]
) -> list[Attachment]:
    if not ids:
        return []
    q = select(Attachment).where(
        Attachment.id.in_(ids), Attachment.user_id == user_id, Attachment.message_id.is_(None)
    )
    return list((await db.execute(q)).scalars())


async def user_storage_bytes(db: AsyncSession, user_id: uuid.UUID) -> int:
    q = select(func.coalesce(func.sum(Attachment.size_bytes), 0)).where(Attachment.user_id == user_id)
    return int((await db.execute(q)).scalar_one())


async def conversation_s3_keys(db: AsyncSession, conv_id: uuid.UUID) -> list[str]:
    q = select(Attachment.s3_key).where(Attachment.conversation_id == conv_id)
    return list((await db.execute(q)).scalars())


async def delete_conversation(db: AsyncSession, conv: Conversation) -> None:
    await db.execute(delete(Attachment).where(Attachment.conversation_id == conv.id))
    await db.delete(conv)
    await db.commit()
