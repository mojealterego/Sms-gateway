"""Lifecycle and accessors for PostgreSQL and Redis resources.

PostgreSQL remains managed by SQLAlchemy because application services and
routes consume AsyncSession. Redis is shared by the API's rate and budget
guards. This module owns initialization and deterministic shutdown.
"""
import logging
from collections.abc import AsyncIterator

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings

logger = logging.getLogger("gateway.resources")

engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    pool_recycle=1800,
    pool_timeout=30,
)
SessionLocal = async_sessionmaker(
    engine,
    expire_on_commit=False,
    class_=AsyncSession,
)

_redis_client: Redis | None = None
_resources_initialized = False


async def init_resources() -> None:
    """Verify PostgreSQL and initialize the shared Redis client.

    PostgreSQL is mandatory in every environment. Redis is mandatory in
    production; in development/test the client is retained after a failed
    ping so its normal retry behavior remains available to callers.
    Repeated calls are safe and do not create additional clients.
    """
    global _redis_client, _resources_initialized

    if _resources_initialized:
        return

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        raise RuntimeError("PostgreSQL initialization failed") from exc

    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
    except Exception as exc:
        await engine.dispose()
        raise RuntimeError("Redis client configuration failed") from exc

    try:
        await client.ping()
    except Exception as exc:
        if settings.app_env == "production":
            try:
                await client.aclose()
            except Exception as close_exc:
                logger.warning(
                    "redis_close_after_startup_failure_failed error_type=%s",
                    type(close_exc).__name__,
                )
            finally:
                await engine.dispose()
            raise RuntimeError("Redis is mandatory in production") from exc
        logger.warning(
            "redis_unavailable_local_mode error_type=%s",
            type(exc).__name__,
        )

    _redis_client = client
    _resources_initialized = True


async def close_resources() -> None:
    """Close Redis and SQLAlchemy resources; safe to call more than once."""
    global _redis_client, _resources_initialized

    client, _redis_client = _redis_client, None
    _resources_initialized = False

    try:
        if client is not None:
            await client.aclose()
    finally:
        await engine.dispose()


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding one transaction-capable DB session."""
    async with SessionLocal() as session:
        yield session


def get_redis() -> Redis:
    """Return the initialized shared Redis client."""
    if _redis_client is None:
        raise RuntimeError("Klient Redis nie został zainicjalizowany.")
    return _redis_client


async def close_db() -> None:
    """Backward-compatible alias for older imports."""
    await close_resources()
