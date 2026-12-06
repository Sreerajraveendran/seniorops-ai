"""Google sign-in, logout, and the current user."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import clear_session_cookie, issue_session_token, set_session_cookie
from app.auth_google import TX_COOKIE, TX_TTL, OIDCError
from app.db import repo
from app.db.models import User, utcnow
from app.deps import client_ip, current_user, db_session, state

if TYPE_CHECKING:
    from app.main import AppState

log = logging.getLogger("seniorops.auth")
router = APIRouter(prefix="/v1/auth", tags=["auth"])
TX_PATH = "/v1/auth/google"


def user_out(u: User) -> dict[str, Any]:
    return {
        "id": str(u.id),
        "email": u.email,
        "name": u.display_name,
        "avatar_url": u.avatar_url,
        "is_admin": u.is_admin,
    }


def _fail(code: str) -> RedirectResponse:
    resp = RedirectResponse(f"/?login_error={code}", status_code=303)
    resp.delete_cookie(TX_COOKIE, path=TX_PATH)
    return resp


@router.get("/google/login", include_in_schema=False)
async def google_login(s: AppState = Depends(state)) -> RedirectResponse:
    if not s.google.configured:
        raise HTTPException(503, "Google sign-in is not configured (GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET).")
    url, tx = s.google.start()
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(
        TX_COOKIE,
        tx,
        max_age=TX_TTL,
        httponly=True,
        secure=s.settings.cookie_secure,
        samesite="lax",
        path=TX_PATH,
    )
    return resp


@router.get("/google/callback", include_in_schema=False)
async def google_callback(
    request: Request,
    code: str = "",
    error: str = "",
    s: AppState = Depends(state),
    db: AsyncSession = Depends(db_session),
) -> RedirectResponse:
    if error:  # e.g. the user pressed Cancel on Google's screen
        return _fail("cancelled")
    try:
        ident = await s.google.finish(
            code, request.query_params.get("state", ""), request.cookies.get(TX_COOKIE, "")
        )
    except OIDCError as e:
        log.warning("google login failed", extra={"reason": e.code})
        return _fail(e.code)

    user = await repo.get_user_by_sub(db, ident.sub)
    if user is None:
        if not s.settings.signup_enabled:
            return _fail("signup_closed")
        limit = s.settings.signups_per_ip_per_hour
        if limit > 0:
            n = await s.kv.incr(f"signup:{client_ip(request)}:{int(time.time() // 3600)}", 3600)
            if n > limit:
                return _fail("too_many_signups")
        # Column defaults apply only at INSERT, so set what we read before the commit.
        user = User(google_sub=ident.sub, email=ident.email, is_active=True, is_admin=False, token_version=0)
        db.add(user)
        log.info("new user signed up")
    if not user.is_active:
        return _fail("account_disabled")
    user.email = ident.email
    user.display_name = ident.name
    user.avatar_url = ident.picture
    if ident.email in s.settings.admin_email_set:
        user.is_admin = True
    user.last_login_at = utcnow()
    await db.commit()

    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(TX_COOKIE, path=TX_PATH)
    set_session_cookie(resp, s.settings, issue_session_token(s.settings, user))
    return resp


@router.get("/me")
async def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return user_out(user)


@router.post("/logout")
async def logout(
    user: User = Depends(current_user), s: AppState = Depends(state), db: AsyncSession = Depends(db_session)
) -> JSONResponse:
    await repo.bump_token_version(db, user.id)  # invalidates the token on every device
    resp = JSONResponse({"status": "signed_out"})
    clear_session_cookie(resp, s.settings)
    return resp
