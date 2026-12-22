"""One-click Google Calendar connect endpoint and Copilot auto-attachment."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.oauth import GOOGLE_CALENDAR_READONLY_SCOPE
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.models import OAuthConnection
from app.db.rls import get_tenant_db
from app.engine.copilot import AvailableOAuthConnection, generate_workflow_from_prompt
from app.engine.llm import LLMCallResult
from app.main import app

URL = "/api/v1/integrations/google-calendar/connect"


class _Db:
    def __init__(self, rows: list[OAuthConnection]) -> None:
        self.rows = rows
        self.sql = ""

    async def scalars(self, statement: Any) -> Any:
        self.sql = str(statement.compile())
        return SimpleNamespace(all=lambda: list(self.rows))

    def add(self, obj: OAuthConnection) -> None:
        obj.id = uuid4()
        self.rows.append(obj)

    async def flush(self) -> None:
        return None


def _conn(ctx: TenantContext, **kw: Any) -> OAuthConnection:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": ctx.tenant_id,
        "workspace_id": ctx.workspace_id,
        "name": "x",
        "provider": "google",
        "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "scopes": [GOOGLE_CALENDAR_READONLY_SCOPE],
        "token_type": "Bearer",
        "status": "connected",
    }
    return OAuthConnection(**{**values, **kw})


async def _connect(ctx: TenantContext, db: _Db, return_to: str | None = None) -> Any:
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    app.dependency_overrides[get_tenant_db] = lambda: db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(URL, json={"return_to": return_to} if return_to else {})
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def ctx() -> TenantContext:
    return TenantContext(user_id=uuid4(), tenant_id=uuid4(), workspace_id=uuid4(), role="owner")


@pytest.fixture
def google_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "oauth_google_client_id", "platform-client")
    monkeypatch.setattr(get_settings(), "oauth_google_client_secret", "platform-secret")


@pytest.mark.asyncio
async def test_connect_creates_readonly_connection_then_reuses_it(
    ctx: TenantContext, google_configured: None
) -> None:
    db = _Db([])
    first = await _connect(ctx, db)
    assert first.status_code == 200
    query = parse_qs(urlsplit(first.json()["authorize_url"]).query)
    assert query["client_id"] == ["platform-client"]
    assert query["scope"] == [GOOGLE_CALENDAR_READONLY_SCOPE]
    assert query["access_type"] == ["offline"]
    assert "platform-secret" not in first.text

    db.rows[0].status, db.rows[0].last_error = "error", "access_denied"
    second = await _connect(ctx, db)
    assert second.json()["connection_id"] == first.json()["connection_id"]
    assert len(db.rows) == 1
    assert (db.rows[0].status, db.rows[0].last_error) == ("pending", None)
    assert "workspace_id" in db.sql and "tenant_id" in db.sql


@pytest.mark.asyncio
async def test_connect_ignores_unrelated_google_connections(
    ctx: TenantContext, google_configured: None
) -> None:
    db = _Db([_conn(ctx, scopes=["openid"]), _conn(ctx, client_id="own-client")])
    resp = await _connect(ctx, db)
    assert resp.status_code == 200
    assert len(db.rows) == 3


@pytest.mark.asyncio
async def test_connect_rejects_open_redirect_and_missing_platform_client(
    ctx: TenantContext, google_configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await _connect(ctx, _Db([]), "https://evil.example.com/x")).status_code == 400
    monkeypatch.setattr(get_settings(), "oauth_google_client_id", None)
    db = _Db([])
    assert (await _connect(ctx, db)).status_code == 503
    assert db.rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status, attached", [("connected", True), ("pending", False)])
async def test_copilot_attaches_connected_calendar_even_if_llm_forgets(
    status: str, attached: bool
) -> None:
    def node(node_id: str, kind: str, **data: Any) -> dict[str, Any]:
        return {
            "id": node_id,
            "type": kind,
            "position": {"x": 0, "y": 0},
            "data": {"label": node_id, **data},
        }

    def tool(name: str, url: str) -> dict[str, Any]:
        return {"name": name, "description": name, "url": url}

    workflow = {
        "schema_version": "1.0",
        "execution_config": {"recursion_limit": 25, "timeout_seconds": 300},
        "nodes": [
            node("s", "start"),
            node(
                "a",
                "agent",
                http_tools=[
                    tool("cal", "https://www.googleapis.com/calendar/v3/calendars/primary/events"),
                    tool("other", "https://api.example.com/x"),
                ],
            ),
            node("e", "end"),
        ],
        "edges": [
            {"id": "1", "source": "s", "target": "a"},
            {"id": "2", "source": "a", "target": "e"},
        ],
    }

    class _LLM:
        async def acomplete(self, **_: Any) -> LLMCallResult:
            return LLMCallResult(
                content=json.dumps({"action": "generate_workflow", "workflow": workflow}),
                model="m",
                prompt_tokens=1,
                completion_tokens=1,
                total_tokens=2,
                estimated_cost_usd=0.0,
            )

    conn = AvailableOAuthConnection(
        id=uuid4(),
        name="Google Calendar",
        provider="google",
        status=status,
        scopes=(GOOGLE_CALENDAR_READONLY_SCOPE,),
    )
    result = await generate_workflow_from_prompt(
        "takvim", llm_client=_LLM(), available_oauth_connections=[conn]
    )
    assert result.workflow is not None
    calendar, other = result.workflow.nodes[1].data.http_tools
    assert calendar.oauth_connection_id == (conn.id if attached else None)
    assert other.oauth_connection_id is None
