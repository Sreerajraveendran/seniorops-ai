"""Google sign-in with Google mocked: fake token endpoint + id_tokens signed by a test RSA key."""

import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth_google import TOKEN_URL, TX_COOKIE, GoogleOIDC
from tests.conftest import GOOGLE_CLIENT_ID

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeGoogle:
    """Answers the token endpoint with an id_token built from `claims` (overridable per test)."""

    def __init__(self) -> None:
        self.overrides: dict = {}
        self.nonce = ""
        self.sub = "google-sub-1"
        self.email = "alice@example.com"
        self.last_form: dict = {}

    def id_token(self) -> str:
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": GOOGLE_CLIENT_ID,
            "sub": self.sub,
            "email": self.email,
            "email_verified": True,
            "name": "Alice",
            "picture": "https://example.com/a.png",
            "nonce": self.nonce,
            "iat": now,
            "exp": now + 3600,
            **self.overrides,
        }
        return jwt.encode(claims, KEY, algorithm="RS256")

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == TOKEN_URL
        self.last_form = parse_qs(request.content.decode())
        return httpx.Response(200, json={"id_token": self.id_token(), "access_token": "x"})


@pytest.fixture
def google(api):
    fake = FakeGoogle()
    api.s.google = GoogleOIDC(
        api.s.settings,
        http=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
        signing_key=lambda _token: KEY.public_key(),
    )
    return fake


def sign_in(api, google, state_override: str | None = None):
    """Run the whole browser flow: /login -> (Google) -> /callback. Returns the callback response."""
    r = api.c.get("/v1/auth/google/login", follow_redirects=False)
    assert r.status_code == 303
    params = parse_qs(urlparse(r.headers["location"]).query)
    assert params["code_challenge_method"] == ["S256"] and params["scope"] == ["openid email profile"]
    assert params["redirect_uri"] == ["http://localhost:8000/v1/auth/google/callback"]
    google.nonce = params["nonce"][0]
    state = state_override if state_override is not None else params["state"][0]
    return api.c.get(f"/v1/auth/google/callback?code=abc&state={state}", follow_redirects=False)


def test_sign_in_creates_user_then_reuses_it(api, google):
    r = sign_in(api, google)
    assert r.status_code == 303 and r.headers["location"] == "/"
    me = api.c.get("/v1/auth/me").json()
    assert me["email"] == "alice@example.com" and me["name"] == "Alice" and not me["is_admin"]
    assert "code_verifier" in google.last_form  # PKCE verifier sent to Google

    google.email = "alice.new@example.com"  # email changed at Google; same sub
    sign_in(api, google)
    me2 = api.c.get("/v1/auth/me").json()
    assert me2["id"] == me["id"] and me2["email"] == "alice.new@example.com"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"aud": "someone-else"}, "invalid_id_token"),
        ({"iss": "https://evil.example.com"}, "invalid_id_token"),
        ({"exp": int(time.time()) - 3600}, "invalid_id_token"),
        ({"nonce": "replayed"}, "nonce_mismatch"),
        ({"email_verified": False}, "email_not_verified"),
    ],
)
def test_rejects_bad_id_tokens(api, google, overrides, code):
    google.overrides = overrides
    r = sign_in(api, google)
    assert r.status_code == 303 and r.headers["location"] == f"/?login_error={code}"
    assert api.c.get("/v1/auth/me").status_code == 401


def test_rejects_state_mismatch_and_missing_tx_cookie(api, google):
    r = sign_in(api, google, state_override="forged")
    assert r.headers["location"] == "/?login_error=state_mismatch"
    api.c.cookies.delete(TX_COOKIE, path="/v1/auth/google")
    r = api.c.get("/v1/auth/google/callback?code=abc&state=x", follow_redirects=False)
    assert r.headers["location"] == "/?login_error=login_expired"


def test_cancel_on_google_screen(api, google):
    r = api.c.get("/v1/auth/google/callback?error=access_denied", follow_redirects=False)
    assert r.headers["location"] == "/?login_error=cancelled"


def test_signup_closed_blocks_new_users_only(api, google):
    sign_in(api, google)  # alice exists
    api.s.settings = api.s.settings.model_copy(update={"signup_enabled": False})
    api.s.google.settings = api.s.settings
    api.c.cookies.clear()
    assert sign_in(api, google).headers["location"] == "/"  # existing user still fine
    google.sub, google.email = "google-sub-2", "bob@example.com"
    assert sign_in(api, google).headers["location"] == "/?login_error=signup_closed"


def test_new_account_ip_limit(api, google):
    api.s.settings = api.s.settings.model_copy(update={"signups_per_ip_per_hour": 2})
    for i in range(2):
        google.sub = f"sub-{i}"
        assert sign_in(api, google).headers["location"] == "/"
    google.sub = "sub-3"
    assert sign_in(api, google).headers["location"] == "/?login_error=too_many_signups"


def test_admin_emails(api, google):
    api.s.settings = api.s.settings.model_copy(update={"admin_emails": "Alice@Example.com, ops@example.com"})
    sign_in(api, google)
    assert api.c.get("/v1/auth/me").json()["is_admin"] is True


def test_logout_revokes_old_tokens(api, google):
    sign_in(api, google)
    old_cookie = api.c.cookies.get("seniorops_session")
    assert api.c.post("/v1/auth/logout").json() == {"status": "signed_out"}
    api.c.cookies.set("seniorops_session", old_cookie)
    assert api.c.get("/v1/auth/me").status_code == 401  # token_version bumped


def test_disabled_user(api, google):
    sign_in(api, google)
    me = api.c.get("/v1/auth/me").json()

    async def disable():
        import uuid

        from app.db.models import User

        async with api.s.sessionmaker() as db:
            u = await db.get(User, uuid.UUID(me["id"]))
            u.is_active = False
            await db.commit()

    api.run(disable)
    assert api.c.get("/v1/auth/me").status_code == 401
    assert sign_in(api, google).headers["location"] == "/?login_error=account_disabled"


def test_login_unconfigured(api):
    api.s.settings = api.s.settings.model_copy(update={"google_client_id": ""})
    api.s.google = GoogleOIDC(api.s.settings)
    assert api.c.get("/v1/auth/google/login", follow_redirects=False).status_code == 503
