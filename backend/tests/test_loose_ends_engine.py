"""Tests for Task 3: engine execution correctness, compiler, timeout, cost, and LLM fixes."""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.engine.compiler import compile_workflow
from app.engine.llm import LiteLLMClient, LLMCallResult
from app.engine.nodes import ExecutionRuntime
from app.engine.state import CostLimitExceededError


class _RecordingLLMClient:
    def __init__(self, responses: list[str], cost_per_call: float = 0.0) -> None:
        self._responses = list(responses)
        self._cost = cost_per_call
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
        **extra: Any,
    ) -> LLMCallResult:
        self.calls.append(
            {
                "provider": provider,
                "model": model,
                "messages": messages,
                "api_key": api_key,
                "extra": extra,
            }
        )
        text = self._responses.pop(0) if self._responses else "ok"
        return LLMCallResult(
            content=text,
            model=f"{provider}/{model}",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            estimated_cost_usd=self._cost,
        )


def _runtime(
    llm: _RecordingLLMClient,
    *,
    tool_executor: Any = None,
    max_cost_usd: float | None = None,
) -> ExecutionRuntime:
    return ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        tool_executor=tool_executor,
        max_cost_usd=max_cost_usd,
    )


@pytest.mark.asyncio
async def test_tool_node_appends_output_message_for_downstream_agent() -> None:
    async def fake_tool(node: Any, state: Any) -> dict[str, Any]:
        return {"output": "Weather is 22C sunny"}

    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "weather_tool", "type": "tool", "position": {"x": 200, "y": 0}, "data": {"label": "Weather", "tool_kind": "http"}},
            {"id": "writer", "type": "agent", "position": {"x": 400, "y": 0}, "data": {"label": "Writer"}},
            {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "weather_tool"},
            {"id": "e2", "source": "weather_tool", "target": "writer"},
            {"id": "e3", "source": "writer", "target": "end"},
        ],
    }

    llm = _RecordingLLMClient(["Great weather report."])
    compiled = compile_workflow(definition, _runtime(llm, tool_executor=fake_tool))
    result = await compiled.ainvoke({"prompt": "Check weather"}, thread_id="t-tool-msg")

    assert result.status == "completed"
    sent_messages = llm.calls[0]["messages"]
    assert any(
        m["role"] == "assistant"
        and "[Tool weather_tool output]\nWeather is 22C sunny" in str(m["content"])
        for m in sent_messages
    )


@pytest.mark.asyncio
async def test_human_approval_edit_appends_message_for_downstream_agent() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "draft", "type": "agent", "position": {"x": 200, "y": 0}, "data": {"label": "Draft"}},
            {
                "id": "review",
                "type": "human_approval",
                "position": {"x": 400, "y": 0},
                "data": {"label": "Review", "allowed_actions": ["approve", "reject", "edit"]},
            },
            {"id": "polish", "type": "agent", "position": {"x": 600, "y": 0}, "data": {"label": "Polish"}},
            {"id": "end", "type": "end", "position": {"x": 800, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "draft"},
            {"id": "e2", "source": "draft", "target": "review"},
            {"id": "e3", "source": "review", "target": "polish", "condition": "edit"},
            {"id": "e4", "source": "polish", "target": "end"},
        ],
    }

    llm = _RecordingLLMClient(["Initial draft", "Polished version"])
    compiled = compile_workflow(definition, _runtime(llm))

    paused = await compiled.ainvoke({"prompt": "Draft note"}, thread_id="t-hitl-msg")
    assert paused.status == "waiting_for_approval"

    resumed = await compiled.aresume(
        {"action": "edit", "edited_output": "Revised by human"},
        thread_id="t-hitl-msg",
    )
    assert resumed.status == "completed"
    polish_messages = llm.calls[1]["messages"]
    assert any(
        m["role"] == "user"
        and "[Human edited output at review]\nRevised by human" in str(m["content"])
        for m in polish_messages
    )


@pytest.mark.asyncio
async def test_router_and_supervisor_prefer_exact_and_longest_match() -> None:
    router_def = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "router",
                "type": "router",
                "position": {"x": 200, "y": 0},
                "data": {
                    "label": "Router",
                    "mode": "llm",
                    "routes": [
                        {"key": "agent", "description": "Default agent"},
                        {"key": "agent_2", "description": "Second agent"},
                    ],
                },
            },
            {"id": "a1", "type": "agent", "position": {"x": 400, "y": -50}, "data": {"label": "A1"}},
            {"id": "a2", "type": "agent", "position": {"x": 400, "y": 50}, "data": {"label": "A2"}},
            {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "router"},
            {"id": "e2", "source": "router", "target": "a1", "condition": "agent"},
            {"id": "e3", "source": "router", "target": "a2", "condition": "agent_2"},
            {"id": "e4", "source": "a1", "target": "end"},
            {"id": "e5", "source": "a2", "target": "end"},
        ],
    }

    llm_router = _RecordingLLMClient(["Please choose agent_2", "From a2"])
    compiled_router = compile_workflow(router_def, _runtime(llm_router))
    res_router = await compiled_router.ainvoke({"prompt": "hi"}, thread_id="t-route-longest")
    assert "a2" in [m["node_id"] for m in res_router.step_metrics]
    assert "a1" not in [m["node_id"] for m in res_router.step_metrics]

    sup_def = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "sup",
                "type": "supervisor",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Supervisor", "managed_agent_ids": ["agent", "agent_2"]},
            },
            {"id": "agent", "type": "agent", "position": {"x": 400, "y": -50}, "data": {"label": "A1"}},
            {"id": "agent_2", "type": "agent", "position": {"x": 400, "y": 50}, "data": {"label": "A2"}},
            {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "sup"},
            {"id": "e2", "source": "sup", "target": "agent", "condition": "agent"},
            {"id": "e3", "source": "sup", "target": "agent_2", "condition": "agent_2"},
            {"id": "e4", "source": "agent", "target": "end"},
            {"id": "e5", "source": "agent_2", "target": "end"},
        ],
    }

    llm_sup = _RecordingLLMClient(["agent_2", "From agent_2"])
    compiled_sup = compile_workflow(sup_def, _runtime(llm_sup))
    res_sup = await compiled_sup.ainvoke({"prompt": "hi"}, thread_id="t-sup-longest")
    assert "agent_2" in [m["node_id"] for m in res_sup.step_metrics]
    assert "agent" not in [m["node_id"] for m in res_sup.step_metrics]


@pytest.mark.asyncio
async def test_image_tool_node_records_cost_and_enforces_guardrail() -> None:
    async def fake_img_tool(node: Any, state: Any) -> dict[str, Any]:
        return {
            "tool_kind": "image",
            "output": "Generated image",
            "estimated_cost_usd": 0.04,
            "artifacts": [{"kind": "image", "filename": "x.png", "data_url": "data:image/png;base64,AA=="}],
        }

    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "img", "type": "tool", "position": {"x": 200, "y": 0}, "data": {"label": "Image", "tool_kind": "image"}},
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "img"},
            {"id": "e2", "source": "img", "target": "end"},
        ],
    }

    compiled = compile_workflow(definition, _runtime(_RecordingLLMClient([]), tool_executor=fake_img_tool))
    result = await compiled.ainvoke({"prompt": "Draw cat"}, thread_id="t-img-cost")
    assert result.status == "completed"
    assert result.total_cost_usd == pytest.approx(0.04)
    img_metric = next(m for m in result.step_metrics if m["node_id"] == "img")
    assert img_metric["estimated_cost_usd"] == pytest.approx(0.04)

    # Guardrail halts before executing image tool when cost already hit limit
    called = False

    async def should_not_run(node: Any, state: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {"output": "nope"}

    guarded_def = {
        "schema_version": "1.0",
        "execution_config": {"recursion_limit": 10, "max_cost_usd": 0.01},
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "a1", "type": "agent", "position": {"x": 150, "y": 0}, "data": {"label": "A1"}},
            {"id": "img", "type": "tool", "position": {"x": 300, "y": 0}, "data": {"label": "Image", "tool_kind": "image"}},
            {"id": "end", "type": "end", "position": {"x": 450, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "a1"},
            {"id": "e2", "source": "a1", "target": "img"},
            {"id": "e3", "source": "img", "target": "end"},
        ],
    }
    guarded = compile_workflow(
        guarded_def,
        _runtime(_RecordingLLMClient(["paid"], cost_per_call=0.02), tool_executor=should_not_run),
    )
    with pytest.raises(CostLimitExceededError):
        await guarded.ainvoke({"prompt": "go"}, thread_id="t-img-guardrail")
    assert called is False


@pytest.mark.asyncio
async def test_agent_passes_response_format_only_when_schema_configured() -> None:
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "structured",
                "type": "agent",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Structured", "structured_output_schema": schema},
            },
            {
                "id": "plain",
                "type": "agent",
                "position": {"x": 400, "y": 0},
                "data": {"label": "Plain"},
            },
            {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "structured"},
            {"id": "e2", "source": "structured", "target": "plain"},
            {"id": "e3", "source": "plain", "target": "end"},
        ],
    }

    llm = _RecordingLLMClient(['{"answer": "42"}', "done"])
    compiled = compile_workflow(definition, _runtime(llm))
    await compiled.ainvoke({"prompt": "question"}, thread_id="t-struct")

    assert llm.calls[0]["extra"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "structured_output", "schema": schema},
    }
    assert "response_format" not in llm.calls[1]["extra"]


@pytest.mark.asyncio
async def test_human_approval_reject_without_edge_routes_to_end() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "approval",
                "type": "human_approval",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Gate", "allowed_actions": ["approve", "reject"]},
            },
            {"id": "after_approve", "type": "agent", "position": {"x": 400, "y": 0}, "data": {"label": "After"}},
            {"id": "end", "type": "end", "position": {"x": 600, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "approval"},
            {"id": "e2", "source": "approval", "target": "after_approve", "condition": "approve"},
            {"id": "e3", "source": "after_approve", "target": "end"},
        ],
    }

    llm = _RecordingLLMClient(["should not run"])
    compiled = compile_workflow(definition, _runtime(llm))

    paused = await compiled.ainvoke({"prompt": "check"}, thread_id="t-hitl-reject")
    assert paused.status == "waiting_for_approval"

    resumed = await compiled.aresume({"action": "reject"}, thread_id="t-hitl-reject")
    assert resumed.status == "completed"
    visited = [m["node_id"] for m in resumed.step_metrics]
    assert "after_approve" not in visited
    assert llm.calls == []


@pytest.mark.asyncio
async def test_non_branching_node_fans_out_to_all_outgoing_edges() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "branch_a", "type": "agent", "position": {"x": 250, "y": -60}, "data": {"label": "A"}},
            {"id": "branch_b", "type": "agent", "position": {"x": 250, "y": 60}, "data": {"label": "B"}},
            {"id": "end", "type": "end", "position": {"x": 500, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "branch_a"},
            {"id": "e2", "source": "start", "target": "branch_b"},
            {"id": "e3", "source": "branch_a", "target": "end"},
            {"id": "e4", "source": "branch_b", "target": "end"},
        ],
    }

    llm = _RecordingLLMClient(["from a", "from b"])
    compiled = compile_workflow(definition, _runtime(llm))
    result = await compiled.ainvoke({"prompt": "fan out"}, thread_id="t-fanout")
    visited = {m["node_id"] for m in result.step_metrics}
    assert "branch_a" in visited
    assert "branch_b" in visited


@pytest.mark.asyncio
async def test_compiler_enforces_timeout_seconds() -> None:
    async def slow_tool(node: Any, state: Any) -> dict[str, Any]:
        await asyncio.sleep(10)
        return {"output": "never"}

    definition = {
        "schema_version": "1.0",
        "execution_config": {"recursion_limit": 10, "timeout_seconds": 5},
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "slow", "type": "tool", "position": {"x": 200, "y": 0}, "data": {"label": "Slow", "tool_kind": "http"}},
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "slow"},
            {"id": "e2", "source": "slow", "target": "end"},
        ],
    }

    compiled = compile_workflow(definition, _runtime(_RecordingLLMClient([]), tool_executor=slow_tool))
    # Force a short timeout for a fast unit test without waiting 5 seconds
    compiled.definition.execution_config.timeout_seconds = 0.05  # type: ignore[assignment]

    with pytest.raises(TimeoutError):
        await compiled.ainvoke({"prompt": "slow"}, thread_id="t-timeout-invoke")

    events = [e async for e in compiled.astream_events({"prompt": "slow"}, thread_id="t-timeout-stream")]
    assert events[-1]["event"] == "run_failed"
    assert "TimeoutError" in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_astream_events_sanitizes_exception_messages() -> None:
    secret = "sk-super-secret-value-12345"

    async def boom_tool(node: Any, state: Any) -> dict[str, Any]:
        raise RuntimeError(f"upstream failed with bearer {secret}")

    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {"id": "boom", "type": "tool", "position": {"x": 200, "y": 0}, "data": {"label": "Boom", "tool_kind": "http"}},
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "boom"},
            {"id": "e2", "source": "boom", "target": "end"},
        ],
    }

    compiled = compile_workflow(definition, _runtime(_RecordingLLMClient([]), tool_executor=boom_tool))
    events = [e async for e in compiled.astream_events({"prompt": "fail"}, thread_id="t-sanitize")]
    assert events[-1]["event"] == "run_failed"
    assert events[-1]["data"]["error"] == "Workflow execution failed (RuntimeError)."
    assert secret not in events[-1]["data"]["error"]


@pytest.mark.asyncio
async def test_llm_acomplete_falls_back_to_settings_openai_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_kwargs: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="hello", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )

    fake_litellm = types.SimpleNamespace(
        acompletion=fake_acompletion,
        completion_cost=lambda completion_response: 0.001,
    )
    monkeypatch.setitem(sys.modules, "litellm", fake_litellm)

    from app.core import config

    monkeypatch.setattr(
        config,
        "get_settings",
        lambda: SimpleNamespace(openai_api_key="sk-from-settings", deepseek_api_key=None),
    )

    client = LiteLLMClient()
    res = await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hi"}],
        api_key=None,
    )
    assert res.content == "hello"
    assert captured_kwargs["api_key"] == "sk-from-settings"
