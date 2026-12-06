"""Async SQLAlchemy engine and session factory."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Settings


def build_engine(settings: Settings) -> AsyncEngine:
    url = settings.database_url_resolved
    if not url:
        raise RuntimeError(
            "No database configured. Set DATABASE_URL (e.g. "
            "postgresql+asyncpg://seniorops:seniorops@localhost:5432/seniorops) or DB_HOST + DB_PASSWORD."
        )
    if url.startswith("sqlite"):
        # Tests: one shared in-memory connection.
        return create_async_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    return create_async_engine(
        url, pool_size=settings.db_pool_size, max_overflow=settings.db_pool_size, pool_pre_ping=True
    )


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def db_ping(engine: AsyncEngine) -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
