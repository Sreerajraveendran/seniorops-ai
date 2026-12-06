"""Google sign-in (OpenID Connect authorization code flow with PKCE, state and nonce)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from app.config import Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ["https://accounts.google.com", "accounts.google.com"]
TX_COOKIE = "oauth_tx"
TX_TTL = 600
_TX_AUD = "seniorops-oauth-tx"


class OIDCError(Exception):
    """`code` is a short, user-safe reason shown on the login screen."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass
class GoogleIdentity:
    sub: str
    email: str
    name: str
    picture: str


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class GoogleOIDC:
    def __init__(
        self,
        settings: Settings,
        http: httpx.AsyncClient | None = None,
        signing_key: Callable[[str], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.http = http or httpx.AsyncClient(timeout=10)
        self._signing_key = signing_key or self._google_signing_key
        self._jwks: jwt.PyJWKClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.google_client_id and self.settings.google_client_secret)

    @property
    def redirect_uri(self) -> str:
        return self.settings.public_base_url.rstrip("/") + "/v1/auth/google/callback"

    def _google_signing_key(self, id_token: str) -> Any:
        if self._jwks is None:
            self._jwks = jwt.PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600)
        return self._jwks.get_signing_key_from_jwt(id_token).key

    def start(self) -> tuple[str, str]:
        """Returns (Google authorize URL, signed transaction cookie value)."""
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        tx = jwt.encode(
            {"state": state, "nonce": nonce, "v": verifier, "aud": _TX_AUD, "exp": int(time.time()) + TX_TTL},
            self.settings.app_secret_key,
            algorithm="HS256",
        )
        params = {
            "client_id": self.settings.google_client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{AUTH_URL}?{urlencode(params)}", tx

    async def finish(self, code: str, state: str, tx_cookie: str) -> GoogleIdentity:
        try:
            tx = jwt.decode(tx_cookie, self.settings.app_secret_key, algorithms=["HS256"], audience=_TX_AUD)
        except jwt.PyJWTError as e:
            raise OIDCError("login_expired", str(e)) from e
        if not code or not secrets.compare_digest(state or "", tx["state"]):
            raise OIDCError("state_mismatch")

        try:
            r = await self.http.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self.settings.google_client_id,
                    "client_secret": self.settings.google_client_secret,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": tx["v"],
                },
            )
        except httpx.HTTPError as e:
            raise OIDCError("google_unreachable", str(e)) from e
        if r.status_code != 200 or "id_token" not in r.json():
            raise OIDCError("token_exchange_failed", r.text[:300])
        id_token = r.json()["id_token"]

        try:
            key = await asyncio.to_thread(self._signing_key, id_token)
            claims = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=self.settings.google_client_id,
                issuer=ISSUERS,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
                leeway=30,
            )
        except jwt.PyJWTError as e:
            raise OIDCError("invalid_id_token", str(e)) from e
        if not secrets.compare_digest(str(claims.get("nonce", "")), tx["nonce"]):
            raise OIDCError("nonce_mismatch")
        if claims.get("email_verified") is not True or not claims.get("email"):
            raise OIDCError("email_not_verified")
        return GoogleIdentity(
            sub=str(claims["sub"]),
            email=str(claims["email"]).lower(),
            name=str(claims.get("name", "")),
            picture=str(claims.get("picture", "")),
        )
