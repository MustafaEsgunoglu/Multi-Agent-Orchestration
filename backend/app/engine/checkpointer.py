"""LangGraph checkpointer lifecycle manager (AsyncPostgresSaver with MemorySaver fallback)."""

from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver

logger = logging.getLogger(__name__)

_checkpointer: BaseCheckpointSaver | None = None
_pool: Any = None


def _to_psycopg_dsn(database_url: str) -> str:
    """Convert SQLAlchemy asyncpg PostgreSQL URLs to standard psycopg libpq DSNs."""
    cleaned = database_url.strip()
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned[len("postgresql+asyncpg://") :]
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


async def init_checkpointer(database_url: str, app_env: str) -> BaseCheckpointSaver:
    """Initialize the process-wide LangGraph checkpointer.

    Uses ``AsyncPostgresSaver`` backed by ``psycopg_pool.AsyncConnectionPool`` when
    ``app_env != "test"``. Falls back cleanly to ``MemorySaver`` if psycopg/libpq is
    unavailable or the database connection cannot be established, without logging
    database credentials.
    """
    global _checkpointer, _pool

    if app_env == "test":
        _pool = None
        _checkpointer = MemorySaver()
        return _checkpointer

    dsn = _to_psycopg_dsn(database_url)
    pool: Any = None
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            conninfo=dsn,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await pool.open()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        _pool = pool
        _checkpointer = saver
        logger.info("Initialized AsyncPostgresSaver checkpointer.")
        return _checkpointer
    except ImportError as exc:
        logger.warning(
            "AsyncPostgresSaver dependencies unavailable (%s); falling back to MemorySaver.",
            type(exc).__name__,
        )
    except Exception as exc:  # noqa: BLE001 — fallback cleanly without exposing DSN/secrets
        logger.warning(
            "Failed to initialize AsyncPostgresSaver (%s); falling back to MemorySaver.",
            type(exc).__name__,
        )

    if pool is not None:
        try:
            await pool.close()
        except Exception as close_exc:  # noqa: BLE001
            logger.warning(
                "Error closing failed checkpointer connection pool (%s).",
                type(close_exc).__name__,
            )

    _pool = None
    _checkpointer = MemorySaver()
    return _checkpointer


def get_checkpointer() -> BaseCheckpointSaver:
    """Return the active checkpointer, lazily creating a MemorySaver for unit tests."""
    global _checkpointer
    if _checkpointer is None:
        _checkpointer = MemorySaver()
    return _checkpointer


async def close_checkpointer() -> None:
    """Close any active PostgreSQL checkpointer connection pool and clear state."""
    global _checkpointer, _pool
    pool = _pool
    _pool = None
    _checkpointer = None
    if pool is not None:
        try:
            await pool.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Error closing checkpointer connection pool (%s).",
                type(exc).__name__,
            )


def set_checkpointer_for_tests(cp: BaseCheckpointSaver | None) -> None:
    """Override the active checkpointer in tests (pass None to reset)."""
    global _checkpointer
    _checkpointer = cp
