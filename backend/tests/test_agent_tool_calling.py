"""Tests for bounded autonomous tool-calling loop in AgentNode."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.engine.llm import LLMCallResult, LLMToolCall
from app.engine.mcp_client import DynamicToolSpec
from app.engine.nodes import ExecutionRuntime, build_agent_node, build_tool_node
from app.engine.state import CostLimitExceededError
from app.schemas.workflow import AgentNode, ToolNode


class SequencedToolLLM:
    """Fake LLM that returns a queued sequence of LLMCallResult objects."""

    def __init__(self, responses: list[LLMCallResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMCallResult:
        self.calls.append(
            {
                "provider": provider,
                "model": model,
                "messages": [dict(m) for m in messages],
                "tools": tools,
            }
        )
        assert self._responses, "SequencedToolLLM ran out of responses"
        return self._responses.pop(0)


class NoToolsKwargLLM:
    """Backward-compatibility fake LLM that does NOT accept a `tools` kwarg."""

    def __init__(self, reply: str = "Plain answer") -> None:
        self._reply = reply
        self.calls: list[list[dict[str, Any]]] = []

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMCallResult:
        self.calls.append([dict(m) for m in messages])
        return LLMCallResult(
            content=self._reply,
            model=f"{provider}/{model}",
            prompt_tokens=20,
            completion_tokens=10,
            total_tokens=30,
            estimated_cost_usd=0.001,
        )


class FakeAgentToolProvider:
    def __init__(
        self,
        specs: list[DynamicToolSpec],
        results: dict[str, dict[str, Any]] | None = None,
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self._specs = specs
        self._results = results or {}
        self._errors = errors or {}
        self.list_calls: list[tuple[list[UUID], list[str] | None]] = []
        self.tool_calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(
        self,
        mcp_server_ids: list[UUID],
        allowed_tool_names: list[str] | None = None,
    ) -> list[DynamicToolSpec]:
        self.list_calls.append((mcp_server_ids, allowed_tool_names))
        return list(self._specs)

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        self.tool_calls.append((tool_name, arguments))
        if tool_name in self._errors:
            raise self._errors[tool_name]
        return self._results.get(tool_name, {"ok": True})


def _crm_tool_spec() -> DynamicToolSpec:
    return DynamicToolSpec(
        name="search_crm",
        description="Search customer records by email or name.",
        parameters_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        source_kind="mcp",
    )


def _agent_node(server_ids: list[UUID], tool_ids: list[str] | None = None) -> AgentNode:
    return AgentNode(
        id="agent_1",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "CRM Agent",
            "system_prompt": "You are a CRM assistant.",
            "mcp_server_ids": server_ids,
            "tool_ids": tool_ids or [],
        },
    )


def _initial_state(prompt: str = "Find Alice in CRM") -> dict[str, Any]:
    return {
        "input": {"prompt": prompt},
        "last_output": prompt,
        "messages": [{"role": "user", "content": prompt}],
        "context": {},
        "total_tokens": 0,
        "total_cost_usd": 0.0,
    }


@pytest.mark.asyncio
async def test_agent_node_multi_turn_tool_calling_accumulates_usage() -> None:
    server_id = uuid4()
    llm = SequencedToolLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                estimated_cost_usd=0.002,
                tool_calls=(
                    LLMToolCall(
                        id="call_1",
                        name="search_crm",
                        arguments={"query": "Alice"},
                    ),
                ),
            ),
            LLMCallResult(
                content="Alice is an active Enterprise customer.",
                model="deepseek/deepseek-chat",
                prompt_tokens=150,
                completion_tokens=30,
                total_tokens=180,
                estimated_cost_usd=0.003,
            ),
        ]
    )
    provider = FakeAgentToolProvider(
        specs=[_crm_tool_spec()],
        results={"search_crm": {"customer": "Alice", "plan": "Enterprise"}},
    )
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
    )

    execute = build_agent_node(_agent_node([server_id]), runtime)
    result = await execute(_initial_state())

    assert provider.list_calls == [([server_id], None)]
    assert provider.tool_calls == [("search_crm", {"query": "Alice"})]
    assert len(llm.calls) == 2
    assert llm.calls[0]["tools"] is not None
    assert llm.calls[0]["tools"][0]["function"]["name"] == "search_crm"

    second_msgs = llm.calls[1]["messages"]
    assert second_msgs[-2]["role"] == "assistant"
    assert second_msgs[-2]["tool_calls"][0]["id"] == "call_1"
    assert second_msgs[-2]["tool_calls"][0]["function"]["name"] == "search_crm"
    assert json.loads(second_msgs[-2]["tool_calls"][0]["function"]["arguments"]) == {
        "query": "Alice"
    }
    assert second_msgs[-1]["role"] == "tool"
    assert second_msgs[-1]["tool_call_id"] == "call_1"
    assert json.loads(second_msgs[-1]["content"]) == {
        "customer": "Alice",
        "plan": "Enterprise",
    }

    assert result["last_output"] == "Alice is an active Enterprise customer."
    assert result["total_tokens"] == 300
    assert result["total_cost_usd"] == pytest.approx(0.005)
    metric = result["step_metrics"][0]
    assert metric["prompt_tokens"] == 250
    assert metric["completion_tokens"] == 50
    assert metric["estimated_cost_usd"] == pytest.approx(0.005)
    assert metric["tool_calls_count"] == 1
    assert metric["tool_names"] == ["search_crm"]
    assert metric["rag_chunks_retrieved"] == 0
    assert "tool_loop_limit_reached" not in metric


@pytest.mark.asyncio
async def test_agent_node_tool_error_recovery() -> None:
    server_id = uuid4()
    llm = SequencedToolLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=80,
                completion_tokens=15,
                total_tokens=95,
                estimated_cost_usd=0.001,
                tool_calls=(
                    LLMToolCall(
                        id="call_err",
                        name="search_crm",
                        arguments={"query": "Bob"},
                    ),
                ),
            ),
            LLMCallResult(
                content="Sorry, the CRM search timed out.",
                model="deepseek/deepseek-chat",
                prompt_tokens=110,
                completion_tokens=20,
                total_tokens=130,
                estimated_cost_usd=0.0015,
            ),
        ]
    )
    provider = FakeAgentToolProvider(
        specs=[_crm_tool_spec()],
        errors={"search_crm": RuntimeError("timeout")},
    )
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
    )

    execute = build_agent_node(_agent_node([server_id]), runtime)
    result = await execute(_initial_state("Find Bob"))

    assert result["last_output"] == "Sorry, the CRM search timed out."
    tool_msg = llm.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool"
    assert tool_msg["tool_call_id"] == "call_err"
    assert json.loads(tool_msg["content"]) == {"error": "timeout"}
    assert result["step_metrics"][0]["tool_calls_count"] == 1
    assert result["step_metrics"][0]["tool_names"] == ["search_crm"]


@pytest.mark.asyncio
async def test_agent_node_max_tool_iterations_exhaustion() -> None:
    server_id = uuid4()
    tool_call_reply = LLMCallResult(
        content="Calling tool",
        model="deepseek/deepseek-chat",
        prompt_tokens=50,
        completion_tokens=10,
        total_tokens=60,
        estimated_cost_usd=0.001,
        tool_calls=(
            LLMToolCall(
                id="call_loop",
                name="search_crm",
                arguments={"query": "loop"},
            ),
        ),
    )
    final_summary = LLMCallResult(
        content="Reached tool limit; summarizing partial findings.",
        model="deepseek/deepseek-chat",
        prompt_tokens=70,
        completion_tokens=25,
        total_tokens=95,
        estimated_cost_usd=0.002,
    )
    llm = SequencedToolLLM([tool_call_reply, tool_call_reply, final_summary])
    provider = FakeAgentToolProvider(
        specs=[_crm_tool_spec()],
        results={"search_crm": {"matches": []}},
    )
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
        max_tool_iterations=2,
    )

    execute = build_agent_node(_agent_node([server_id]), runtime)
    result = await execute(_initial_state("Keep searching"))

    assert len(llm.calls) == 3
    assert llm.calls[0]["tools"] is not None
    assert llm.calls[1]["tools"] is not None
    assert llm.calls[2]["tools"] is None
    assert len(provider.tool_calls) == 2
    assert result["last_output"] == "Reached tool limit; summarizing partial findings."
    assert result["total_tokens"] == 215
    assert result["total_cost_usd"] == pytest.approx(0.004)
    metric = result["step_metrics"][0]
    assert metric["prompt_tokens"] == 170
    assert metric["completion_tokens"] == 45
    assert metric["estimated_cost_usd"] == pytest.approx(0.004)
    assert metric["tool_calls_count"] == 2
    assert metric["tool_names"] == ["search_crm", "search_crm"]
    assert metric["tool_loop_limit_reached"] is True


@pytest.mark.asyncio
async def test_agent_node_cost_guardrail_halts_mid_loop() -> None:
    server_id = uuid4()
    llm = SequencedToolLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                estimated_cost_usd=0.006,
                tool_calls=(
                    LLMToolCall(
                        id="call_expensive",
                        name="search_crm",
                        arguments={"query": "expensive"},
                    ),
                ),
            ),
            LLMCallResult(
                content="Should never be called",
                model="deepseek/deepseek-chat",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                estimated_cost_usd=0.001,
            ),
        ]
    )
    provider = FakeAgentToolProvider(specs=[_crm_tool_spec()])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
        max_cost_usd=0.005,
    )

    execute = build_agent_node(_agent_node([server_id]), runtime)
    with pytest.raises(CostLimitExceededError):
        await execute(_initial_state("Expensive query"))

    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_agent_node_backward_compat_no_tools_kwarg() -> None:
    llm = NoToolsKwargLLM("Hello without tools")
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
    )

    execute = build_agent_node(_agent_node([]), runtime)
    result = await execute(_initial_state("Say hi"))

    assert result["last_output"] == "Hello without tools"
    assert len(llm.calls) == 1
    metric = result["step_metrics"][0]
    assert metric["tool_calls_count"] == 0
    assert metric["tool_names"] == []
    assert "tool_loop_limit_reached" not in metric


@pytest.mark.asyncio
async def test_agent_node_backward_compat_server_ids_without_provider() -> None:
    llm = NoToolsKwargLLM("No provider bound")
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=None,
    )

    execute = build_agent_node(_agent_node([uuid4()]), runtime)
    result = await execute(_initial_state("Say hi"))

    assert result["last_output"] == "No provider bound"
    assert result["step_metrics"][0]["tool_calls_count"] == 0
    assert result["step_metrics"][0]["tool_names"] == []


@pytest.mark.asyncio
async def test_agent_node_blocks_disallowed_tool_call() -> None:
    server_id = uuid4()
    llm = SequencedToolLLM(
        [
            LLMCallResult(
                content="",
                model="deepseek/deepseek-chat",
                prompt_tokens=60,
                completion_tokens=15,
                total_tokens=75,
                estimated_cost_usd=0.001,
                tool_calls=(
                    LLMToolCall(
                        id="call_blocked",
                        name="delete_database",
                        arguments={"confirm": True},
                    ),
                ),
            ),
            LLMCallResult(
                content="I am not allowed to call delete_database.",
                model="deepseek/deepseek-chat",
                prompt_tokens=90,
                completion_tokens=15,
                total_tokens=105,
                estimated_cost_usd=0.001,
            ),
        ]
    )
    provider = FakeAgentToolProvider(specs=[_crm_tool_spec()])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        agent_tool_provider=provider,
    )

    execute = build_agent_node(_agent_node([server_id]), runtime)
    result = await execute(_initial_state("Delete the database"))

    assert provider.tool_calls == []
    tool_msg = llm.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool"
    assert tool_msg["tool_call_id"] == "call_blocked"
    assert json.loads(tool_msg["content"]) == {
        "error": "Tool 'delete_database' is not allowed for this agent."
    }
    assert result["last_output"] == "I am not allowed to call delete_database."
    assert result["step_metrics"][0]["tool_calls_count"] == 0
    assert result["step_metrics"][0]["tool_names"] == []


@pytest.mark.asyncio
async def test_build_tool_node_records_rag_chunks_retrieved_with_tool_executor() -> None:
    node = ToolNode(
        id="tool_rag_1",
        type="tool",
        position={"x": 0, "y": 0},
        data={
            "label": "Search KB",
            "tool_kind": "rag",
            "rag_top_k": 4,
        },
    )

    async def fake_tool_executor(_node: ToolNode, _state: dict[str, Any]) -> dict[str, Any]:
        return {
            "tool_kind": "rag",
            "chunk_count": 3,
            "output": "matched snippets",
        }

    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        tool_executor=fake_tool_executor,
    )

    execute = build_tool_node(node, runtime)
    result = await execute(_initial_state("query"))

    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 3
