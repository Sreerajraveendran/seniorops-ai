"""The app's own session token (signed JWT in an httpOnly cookie). Google is only used to sign in."""

from __future__ import annotations

import time
from typing import Any

import jwt
from fastapi import Response

from app.config import Settings
from app.db.models import User

SESSION_COOKIE = "seniorops_session"
_ALG = "HS256"
_AUD = "seniorops-session"


def issue_session_token(settings: Settings, user: User) -> str:
    now = int(time.time())
    claims = {
        "sub": str(user.id),
        "ver": user.token_version,
        "aud": _AUD,
        "iat": now,
        "exp": now + settings.auth_token_ttl_hours * 3600,
    }
    return jwt.encode(claims, settings.app_secret_key, algorithm=_ALG)


def decode_session_token(settings: Settings, token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(token, settings.app_secret_key, algorithms=[_ALG], audience=_AUD)
    except jwt.PyJWTError:
        return None


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.auth_token_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=settings.cookie_secure, samesite="lax")
