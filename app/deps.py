"""Shared FastAPI dependencies: app state, DB session, current user, rate limiting."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SESSION_COOKIE, decode_session_token
from app.db.models import User

if TYPE_CHECKING:
    from app.main import AppState


def state(request: Request) -> AppState:
    return request.app.state.s


async def db_session(s: AppState = Depends(state)) -> AsyncIterator[AsyncSession]:
    async with s.sessionmaker() as session:
        yield session


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def current_user(
    request: Request, s: AppState = Depends(state), db: AsyncSession = Depends(db_session)
) -> User:
    token = request.cookies.get(SESSION_COOKIE, "")
    header = request.headers.get("authorization", "")
    if not token and header.lower().startswith("bearer "):
        token = header[7:].strip()
    claims = decode_session_token(s.settings, token) if token else None
    if not claims:
        raise HTTPException(401, "not signed in")
    try:
        user = await db.get(User, uuid.UUID(claims["sub"]))
    except (ValueError, KeyError):
        user = None
    if not user or not user.is_active or user.token_version != claims.get("ver"):
        raise HTTPException(401, "session expired; sign in again")
    return user


async def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "admin only")
    return user


async def rate_limited_user(user: User = Depends(current_user), s: AppState = Depends(state)) -> User:
    """Per-user sliding minute window, shared across replicas when Redis is configured."""
    limit = s.settings.rate_limit_per_minute
    if limit > 0:
        count = await s.kv.incr(f"rl:{user.id}:{int(time.time() // 60)}", 120)
        if count > limit:
            raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": "60"})
    return user
