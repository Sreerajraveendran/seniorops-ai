"""FastAPI service: Google sign-in, persistent conversations, chat (JSON + SSE), uploads,
human-approval actions, health and metrics."""

from __future__ import annotations

import json
import logging
import shlex
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.loop import Agent, HistoryRebuilder, TurnResult
from app.api import attachments as attachments_api
from app.api import auth as auth_api
from app.api import conversations as conversations_api
from app.auth_google import GoogleOIDC
from app.config import Settings, get_settings
from app.db import repo
from app.db.engine import build_engine, build_sessionmaker, db_ping
from app.db.models import Base, Conversation, User
from app.deps import db_session, rate_limited_user, state
from app.files import compose_user_turn
from app.llm.base import LLMError
from app.llm.factory import build_provider
from app.memory.store import ActionStore, SessionStore, build_kv
from app.observability import HTTP_LATENCY, HTTP_REQUESTS, setup_logging
from app.rag.store import KnowledgeBase
from app.storage.blob import build_blob_store
from app.tools.registry import ToolContext, ToolExecutor, build_tools, run_subprocess
from app.tools.safety import classify_command, redact

log = logging.getLogger("seniorops.api")
STATIC = Path(__file__).parent / "static"


class AppState:
    def __init__(self, settings: Settings) -> None:
        if not settings.app_secret_key:
            raise RuntimeError(
                "APP_SECRET_KEY is required (signs login sessions). Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        self.settings = settings
        self.engine = build_engine(settings)
        self.sessionmaker = build_sessionmaker(self.engine)
        self.kv = build_kv(settings.redis_url)
        self.sessions = SessionStore(self.kv, settings.session_ttl_seconds)
        self.actions = ActionStore(self.kv)
        self.blobs = build_blob_store(settings)
        self.google = GoogleOIDC(settings)
        self.kb = KnowledgeBase.from_directory(settings.knowledge_dir)
        self.executor = ToolExecutor(build_tools(settings))
        self.agent: Agent | None = None
        self.llm_error = ""
        try:
            llm = build_provider(settings)
            self.agent = Agent(llm, self.executor, self.sessions, settings.agent_max_tool_iterations)
        except LLMError as e:
            self.llm_error = str(e)
            log.warning("LLM not configured: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    app.state.s = AppState(settings)
    s: AppState = app.state.s
    if settings.database_url_resolved.startswith("sqlite"):
        # SQLite is for tests only; Postgres schemas are managed by Alembic migrations.
        async with s.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    log.info("started", extra={"provider": s.agent.llm.name if s.agent else "none"})
    yield
    await s.google.http.aclose()
    await s.engine.dispose()


app = FastAPI(title="SeniorOps AI", version="0.2.0", lifespan=lifespan)
_origins = [o.strip() for o in get_settings().cors_origins.split(",") if o.strip()]
if _origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
app.include_router(auth_api.router)
app.include_router(conversations_api.router)
app.include_router(attachments_api.router)


@app.middleware("http")
async def metrics_mw(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")
    HTTP_REQUESTS.labels(path, request.method, str(response.status_code)).inc()
    HTTP_LATENCY.labels(path).observe(time.perf_counter() - start)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def require_agent(s: AppState) -> Agent:
    if s.agent is None:
        raise HTTPException(503, s.llm_error or "LLM not configured")
    return s.agent


# --------------------------------------------------------------------------- models


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    conversation_id: uuid.UUID | None = None
    attachment_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5)


class ApproveRequest(BaseModel):
    confirm: str = Field(default="", description="For destructive actions, repeat the action id")


# --------------------------------------------------------------------------- routes


@app.get("/", include_in_schema=False)
async def index(s: AppState = Depends(state)) -> FileResponse:
    if not s.settings.serve_ui:  # on AWS the page comes from S3 via CloudFront
        raise HTTPException(404, "UI is served separately")
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(s: AppState = Depends(state)) -> JSONResponse:
    kv_ok = await s.kv.ping()
    db_ok = await db_ping(s.engine)
    ready = s.agent is not None and kv_ok and db_ok
    body = {
        "ready": ready,
        "llm": {"provider": s.agent.llm.name, "model": s.agent.llm.model} if s.agent else s.llm_error,
        "store": "ok" if kv_ok else "unreachable",
        "database": "ok" if db_ok else "unreachable",
        # Reported but not gating: broken uploads must not take chat offline.
        "uploads": "disabled" if s.blobs is None else ("ok" if await s.blobs.healthy() else "unreachable"),
        "google_login": s.google.configured,
        "knowledge_chunks": len(s.kb.chunks),
        "tools": [t.name for t in s.executor.specs],
    }
    return JSONResponse(body, status_code=200 if ready else 503)


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# --------------------------------------------------------------------------- chat


class Turn:
    """Everything one chat turn needs, prepared before the agent runs."""

    def __init__(self, conv: Conversation, user_message_id: uuid.UUID, llm_text: str) -> None:
        self.conv_id = conv.id
        self.user_message_id = user_message_id
        self.llm_text = llm_text


async def prepare_turn(req: ChatRequest, user: User, db: AsyncSession, s: AppState) -> Turn:
    limit = s.settings.daily_message_limit
    if limit > 0 and await repo.count_user_messages_today(db, user.id) >= limit:
        raise HTTPException(429, f"daily limit of {limit} messages reached; try again tomorrow")

    if req.conversation_id:
        conv = await repo.get_conversation(db, user.id, req.conversation_id)
        if not conv:
            raise HTTPException(404, "conversation not found")
    else:
        conv = await repo.create_conversation(db, user.id, req.message.strip().splitlines()[0][:60])

    wanted = list(dict.fromkeys(req.attachment_ids))
    atts = await repo.unlinked_attachments(db, user.id, wanted)
    if len(atts) != len(wanted):
        raise HTTPException(400, "unknown or already-sent attachment")

    msg = await repo.add_message(db, conv, "user", req.message)
    for a in atts:
        a.message_id, a.conversation_id = msg.id, conv.id
    await db.commit()
    return Turn(conv, msg.id, compose_user_turn(req.message, atts, s.settings.max_attachment_chars))


def make_rebuilder(s: AppState, turn: Turn) -> HistoryRebuilder:
    async def rebuild() -> list[tuple[str, str]]:
        async with s.sessionmaker() as db:
            msgs = await repo.recent_messages(db, turn.conv_id, s.settings.history_rebuild_messages + 1)
        pairs: list[tuple[str, str]] = []
        for m in msgs:
            if m.id == turn.user_message_id:  # the current turn is appended by the agent itself
                continue
            text = (
                compose_user_turn(m.content, m.attachments, s.settings.max_attachment_chars)
                if m.role == "user"
                else m.content
            )
            pairs.append((m.role, text))
        return pairs[-s.settings.history_rebuild_messages :]

    return rebuild


async def save_reply(s: AppState, turn: Turn, result: TurnResult, model: str) -> None:
    # Fresh session: for streaming responses the request-scoped session is already closed.
    async with s.sessionmaker() as db:
        conv = await db.get(Conversation, turn.conv_id)
        if conv is None:  # deleted mid-turn
            return
        if result.error:
            await repo.add_message(db, conv, "error", result.error, model=model)
        else:
            await repo.add_message(
                db,
                conv,
                "assistant",
                result.reply,
                tool_calls=result.tool_calls or None,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                latency_ms=int(result.latency_s * 1000),
                model=model,
            )


def tool_ctx(s: AppState, turn: Turn, user: User) -> ToolContext:
    return ToolContext(
        settings=s.settings, kb=s.kb, actions=s.actions, session_id=str(turn.conv_id), user_id=str(user.id)
    )


async def pending_for(s: AppState, user: User, conv_id: uuid.UUID) -> list[dict[str, Any]]:
    return [
        a
        for a in await s.actions.list("pending")
        if a.get("user_id") == str(user.id) and a["session_id"] == str(conv_id)
    ]


@app.post("/v1/chat")
async def chat(
    req: ChatRequest,
    user: User = Depends(rate_limited_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> dict[str, Any]:
    agent = require_agent(s)
    turn = await prepare_turn(req, user, db, s)
    ctx, rebuild = tool_ctx(s, turn, user), make_rebuilder(s, turn)
    result = await agent.run(str(turn.conv_id), turn.llm_text, ctx, rebuild)
    await save_reply(s, turn, result, agent.llm.model)
    if result.error:
        raise HTTPException(502, result.error)
    return {
        "conversation_id": str(turn.conv_id),
        "reply": result.reply,
        "tool_calls": result.tool_calls,
        "pending_actions": await pending_for(s, user, turn.conv_id),
        "usage": {
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cache_read_tokens": result.cache_read_tokens,
            "iterations": result.iterations,
            "latency_s": round(result.latency_s, 2),
        },
        "model": {"provider": agent.llm.name, "model": agent.llm.model},
    }


@app.post("/v1/chat/stream")
async def chat_stream(
    req: ChatRequest,
    user: User = Depends(rate_limited_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> StreamingResponse:
    agent = require_agent(s)
    turn = await prepare_turn(req, user, db, s)
    ctx, rebuild = tool_ctx(s, turn, user), make_rebuilder(s, turn)

    async def events():
        yield f"event: session\ndata: {json.dumps({'conversation_id': str(turn.conv_id)})}\n\n"
        async for ev in agent.stream(str(turn.conv_id), turn.llm_text, ctx, rebuild):
            if ev["type"] == "done":
                r = ev["result"]
                await save_reply(s, turn, r, agent.llm.model)
                ev = {
                    "type": "done",
                    "usage": {
                        "input_tokens": r.input_tokens,
                        "output_tokens": r.output_tokens,
                        "iterations": r.iterations,
                        "latency_s": round(r.latency_s, 2),
                    },
                }
            yield f"event: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------- actions


async def owned_action(s: AppState, user: User, action_id: str) -> dict[str, Any]:
    action = await s.actions.get(action_id)
    if not action or action.get("user_id") != str(user.id):
        raise HTTPException(404, "action not found")
    if action["status"] != "pending":
        raise HTTPException(409, f"action is {action['status']}")
    return action


@app.get("/v1/actions")
async def list_actions(
    status: str | None = None, user: User = Depends(rate_limited_user), s: AppState = Depends(state)
) -> list[dict[str, Any]]:
    return [a for a in await s.actions.list(status) if a.get("user_id") == str(user.id)]


@app.post("/v1/actions/{action_id}/reject")
async def reject_action(
    action_id: str, user: User = Depends(rate_limited_user), s: AppState = Depends(state)
) -> dict[str, Any]:
    action = await owned_action(s, user, action_id)
    action["status"] = "rejected"
    await s.actions.update(action)
    log.info("action rejected", extra={"session_id": action["session_id"]})
    return action


@app.post("/v1/actions/{action_id}/approve")
async def approve_action(
    action_id: str,
    body: ApproveRequest,
    user: User = Depends(rate_limited_user),
    s: AppState = Depends(state),
) -> dict[str, Any]:
    action = await owned_action(s, user, action_id)
    verdict = classify_command(action["command"])  # re-check at execution time
    if verdict.risk == "blocked":
        raise HTTPException(403, f"blocked by policy: {verdict.reason}")
    if verdict.risk == "destructive" and body.confirm != action_id:
        raise HTTPException(412, 'destructive action: resend with {"confirm": "<action id>"}')

    action["approved_at"] = time.time()
    if not s.settings.actions_execution_enabled:
        action["status"] = "approved"
        action["note"] = "Execution disabled on this deployment; run the command manually."
    elif not user.is_admin:
        action["status"] = "approved"
        action["note"] = "Only admins can execute commands on the server; run the command manually."
    elif verdict.risk == "write" and any(c in action["command"] for c in ";&|`$<>"):
        action["status"] = "approved"
        action["note"] = "Shell constructs are never auto-executed; run manually."
    else:
        code, out = await run_subprocess(shlex.split(action["command"]), timeout=120)
        action["status"] = "executed" if code == 0 else "failed"
        action["exit_code"] = code
        action["output"] = redact(out)[-8000:]
    await s.actions.update(action)
    log.info("action %s", action["status"], extra={"session_id": action["session_id"]})
    return action
