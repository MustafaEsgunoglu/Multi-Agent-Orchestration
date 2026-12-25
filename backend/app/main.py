"""FastAPI application entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.tenant import TenantContext
from app.db.base import get_engine, get_session_factory
from app.db.models import Tenant, Workspace
from app.db.rls import set_tenant_context
from app.engine.checkpointer import close_checkpointer, init_checkpointer
from app.rag.catalog import ensure_catalog_synced

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Perform best-effort startup catalog backfill across active workspaces."""
    try:
        session_factory = get_session_factory()
        async with session_factory() as db:
            tenant_ids = (await db.scalars(select(Tenant.id))).all()
        for tenant_id in tenant_ids:
            async with session_factory() as db, db.begin():
                await set_tenant_context(db, tenant_id)
                workspace_ids = (
                    await db.scalars(
                        select(Workspace.id).where(Workspace.tenant_id == tenant_id)
                    )
                ).all()
                for workspace_id in workspace_ids:
                    ctx = TenantContext(
                        user_id=UUID(int=0),
                        tenant_id=tenant_id,
                        workspace_id=workspace_id,
                        role="system",
                    )
                    await ensure_catalog_synced(db, ctx)
    except Exception as exc:  # noqa: BLE001 - startup backfill is strictly best-effort
        logger.warning("Startup catalog backfill skipped: %s", exc)
    settings = get_settings()
    await init_checkpointer(settings.database_url, settings.app_env)
    try:
        yield
    finally:
        await close_checkpointer()
        await get_engine().dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        return {"status": "ok", "env": settings.app_env}

    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
