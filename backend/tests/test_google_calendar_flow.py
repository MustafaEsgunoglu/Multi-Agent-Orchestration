"""Google Calendar agent flow: OAuth bearer, date context, empty-tool guard, visible Copilot errors."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.api.v1 import copilot as copilot_api
from app.core.tenant import TenantContext, get_current_tenant_context
from app.db.rls import get_tenant_db
from app.engine.copilot import COPILOT_SYSTEM_PROMPT
from app.engine.llm import LLMCallResult, LLMToolCall
from app.engine.nodes import ExecutionRuntime, build_agent_node
from app.engine.tool_runtime import DefaultAgentToolProvider
from app.main import app as fastapi_app
from app.schemas.workflow import AgentHttpToolSpec, AgentNode, AgentOpenApiToolBinding


class _LLM:
    def __init__(self, responses: list[LLMCallResult]) -> None:
        self.responses = responses
        self.calls: list[list[dict[str, Any]]] = []

    async def acomplete(self, *, messages: list[dict[str, Any]], **_: Any) -> LLMCallResult:
        self.calls.append([dict(m) for m in messages])
        return self.responses.pop(0)


def _result(content: str = "", tool_calls: tuple[LLMToolCall, ...] = ()) -> LLMCallResult:
    return LLMCallResult(
        content=content,
        model="deepseek/deepseek-chat",
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        estimated_cost_usd=0.0,
        tool_calls=tool_calls,
    )


def _calendar_spec_from_prompt() -> dict[str, Any]:
    line = next(
        ln for ln in COPILOT_SYSTEM_PROMPT.splitlines() if '"name": "list_calendar_events"' in ln
    )
    return json.loads(line)


def _node(**data: Any) -> AgentNode:
    return AgentNode(
        id="cal", type="agent", position={"x": 0, "y": 0}, data={"label": "Takvim", **data}
    )


_STATE: dict[str, Any] = {
    "input": {"prompt": "Bu hafta?"},
    "last_output": "Bu hafta?",
    "messages": [{"role": "user", "content": "Bu hafta?"}],
    "context": {},
}


@pytest.mark.asyncio
async def test_copilot_calendar_recipe_calls_google_with_oauth_token_and_current_date() -> None:
    oauth_id = uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": [{"summary": "Final"}]})

    async def resolve_oauth(connection_id: UUID) -> str:
        assert connection_id == oauth_id
        return "google-access-token"

    recipe = {**_calendar_spec_from_prompt(), "oauth_connection_id": str(oauth_id)}
    node = _node(http_tools=[AgentHttpToolSpec.model_validate(recipe)])
    args = {
        "timeMin": "2026-12-21T00:00:00+03:00",
        "timeMax": "2026-12-28T00:00:00+03:00",
        "singleEvents": "true",
        "orderBy": "startTime",
    }
    llm = _LLM(
        [
            _result(tool_calls=(LLMToolCall(id="c1", name="list_calendar_events", arguments=args),)),
            _result("Özet"),
        ]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DefaultAgentToolProvider(
            None,  # type: ignore[arg-type]
            uuid4(),
            uuid4(),
            http_client=client,
            oauth_token_resolver=resolve_oauth,
        )
        runtime = ExecutionRuntime(
            tenant_id=uuid4(), workspace_id=uuid4(), llm_client=llm, agent_tool_provider=provider
        )
        out = await build_agent_node(node, runtime)(_STATE)  # type: ignore[arg-type]

    assert out["last_output"] == "Özet"
    assert seen[0].url.path == "/calendar/v3/calendars/primary/events"
    assert dict(seen[0].url.params) == args
    assert seen[0].headers["authorization"] == "Bearer google-access-token"
    assert re.search(
        r"Current date and time: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d",
        llm.calls[0][0]["content"],
    )


@pytest.mark.asyncio
async def test_agent_fails_instead_of_answering_when_configured_api_has_no_operations() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"kind": "discovery#restDescription", "resources": {}})

    node = _node(openapi_tools=[AgentOpenApiToolBinding(spec_url="https://example.com/rest")])
    llm = _LLM([_result("uydurma")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DefaultAgentToolProvider(None, uuid4(), uuid4(), http_client=client)  # type: ignore[arg-type]
        runtime = ExecutionRuntime(
            tenant_id=uuid4(), workspace_id=uuid4(), llm_client=llm, agent_tool_provider=provider
        )
        with pytest.raises(ValueError, match="no callable"):
            await build_agent_node(node, runtime)(_STATE)  # type: ignore[arg-type]
    assert llm.calls == []


@pytest.mark.asyncio
async def test_copilot_unexpected_error_is_readable_by_browser_and_hides_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = TenantContext(user_id=uuid4(), tenant_id=uuid4(), workspace_id=uuid4(), role="owner")

    class _Empty:
        def scalars(self) -> _Empty:
            return self

        def all(self) -> list[Any]:
            return []

    class _Db:
        async def execute(self, _: Any) -> _Empty:
            return _Empty()

    async def noop(*_: Any, **__: Any) -> None:
        return None

    async def empty_catalog(*_: Any, **__: Any) -> Any:
        from app.rag.catalog import CatalogSearchResult

        return CatalogSearchResult(workflows=[], pool_nodes=[])

    async def boom(*_: Any, **__: Any) -> Any:
        raise ImportError("sk-secret-value")

    monkeypatch.setattr(copilot_api, "ensure_catalog_synced", noop)
    monkeypatch.setattr(copilot_api, "search_catalog", empty_catalog)
    monkeypatch.setattr(copilot_api, "generate_workflow_from_prompt", boom)
    fastapi_app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    fastapi_app.dependency_overrides[get_tenant_db] = lambda: _Db()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            resp = await client.post(
                "/api/v1/copilot/generate",
                json={"prompt": "takvim"},
                headers={"Origin": "http://localhost:3000"},
            )
    finally:
        fastapi_app.dependency_overrides.clear()

    assert resp.status_code == 502
    assert resp.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "ImportError" in resp.json()["detail"]
    assert "sk-secret-value" not in resp.text
