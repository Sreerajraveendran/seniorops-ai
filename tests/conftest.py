from __future__ import annotations

from typing import Any

import pytest

from app.config import Settings
from app.llm.base import LLMProvider, LLMResponse, ToolCall, ToolResult, ToolSpec
from app.memory.store import ActionStore, MemoryKV, SessionStore
from app.rag.store import KnowledgeBase
from app.tools.registry import ToolContext, ToolExecutor, build_tools


class FakeLLM(LLMProvider):
    """Scripted provider: each item is either a str (final answer) or a list of ToolCalls."""

    name = "fake"
    model = "fake-1"

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[list[dict[str, Any]]] = []

    def user_message(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def tool_result_messages(self, results: list[ToolResult]) -> list[dict[str, Any]]:
        return [{"role": "tool", "results": [r.__dict__ for r in results]}]

    async def complete(
        self, system: str, history: list[dict[str, Any]], tools: list[ToolSpec], on_text=None
    ) -> LLMResponse:
        self.calls.append(list(history))
        step = self.script.pop(0) if self.script else "done"
        if isinstance(step, str):
            if on_text:  # stream word by word, like a real provider
                for i, word in enumerate(step.split(" ")):
                    await on_text(word if i == 0 else " " + word)
            return LLMResponse(step, [], "end", {"role": "assistant", "content": step}, 10, 5)
        return LLMResponse(
            "", step, "tool_use", {"role": "assistant", "tool_calls": [c.__dict__ for c in step]}, 10, 5
        )


TEST_SECRET = "test-secret-key-0123456789-abcdefghijklmnopqrstuvwxyz"
GOOGLE_CLIENT_ID = "test-client.apps.googleusercontent.com"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        knowledge_dir="knowledge",
        tool_linters_enabled=False,
        rate_limit_per_minute=1000,
        database_url="sqlite+aiosqlite:///:memory:",
        app_secret_key=TEST_SECRET,
        google_client_id=GOOGLE_CLIENT_ID,
        google_client_secret="test-client-secret",
    )


@pytest.fixture
def kb() -> KnowledgeBase:
    return KnowledgeBase.from_directory("knowledge")


@pytest.fixture
def stores():
    kv = MemoryKV()
    return SessionStore(kv, 3600), ActionStore(kv), kv


@pytest.fixture
def ctx(settings, kb, stores) -> ToolContext:
    return ToolContext(settings=settings, kb=kb, actions=stores[1], session_id="s1")


@pytest.fixture
def executor(settings) -> ToolExecutor:
    return ToolExecutor(build_tools(settings))


def call(name: str, **args: Any) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=args)


# --------------------------------------------------------------------------- API test client


class ApiClient:
    """TestClient plus helpers to create users and act as them."""

    def __init__(self, client, state) -> None:
        self.c = client
        self.s = state

    def run(self, fn, *args):
        return self.c.portal.call(fn, *args)

    def make_user(self, email: str = "a@example.com", is_admin: bool = False):
        from app.db.models import User

        async def create():
            async with self.s.sessionmaker() as db:
                u = User(
                    google_sub=f"sub-{email}",
                    email=email,
                    display_name=email.split("@")[0],
                    is_admin=is_admin,
                    is_active=True,
                    token_version=0,
                )
                db.add(u)
                await db.commit()
                return u

        return self.run(create)

    def login_as(self, user) -> None:
        from app.auth import SESSION_COOKIE, issue_session_token

        self.c.cookies.set(SESSION_COOKIE, issue_session_token(self.s.settings, user))


@pytest.fixture
def api(settings, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.storage.blob import MemoryBlobStore

    monkeypatch.setattr(main, "get_settings", lambda: settings)
    with TestClient(main.app) as c:
        s = c.app.state.s
        s.blobs = MemoryBlobStore()
        yield ApiClient(c, s)


@pytest.fixture
def signed_in(api):
    """An ApiClient already signed in as a normal user (api.user)."""
    api.user = api.make_user()
    api.login_as(api.user)
    return api
