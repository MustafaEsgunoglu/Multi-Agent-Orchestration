"""Tests for LiteLLMClient normalized tool-calling support."""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest

from app.engine.llm import LiteLLMClient, LLMCallResult, LLMToolCall


def _make_fake_litellm(
    monkeypatch: pytest.MonkeyPatch,
    *,
    content: str | None = "",
    tool_calls: Any = None,
    cost: float = 0.001,
) -> list[dict[str, Any]]:
    """Install a fake `litellm` module into sys.modules and record kwargs."""
    captured_kwargs: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        captured_kwargs.append(kwargs)
        message = SimpleNamespace(content=content, tool_calls=tool_calls)
        choice = SimpleNamespace(message=message)
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        return SimpleNamespace(choices=[choice], usage=usage)

    def fake_completion_cost(*, completion_response: Any) -> float:
        return cost

    fake_mod = types.ModuleType("litellm")
    fake_mod.acompletion = fake_acompletion  # type: ignore[attr-defined]
    fake_mod.completion_cost = fake_completion_cost  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "litellm", fake_mod)
    return captured_kwargs


def test_llm_call_result_defaults_tool_calls_to_empty_tuple() -> None:
    result = LLMCallResult(
        content="hi",
        model="gpt-4o-mini",
        prompt_tokens=1,
        completion_tokens=2,
        total_tokens=3,
        estimated_cost_usd=0.0,
    )
    assert result.tool_calls == ()


@pytest.mark.asyncio
async def test_acomplete_parses_object_style_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_calls = [
        SimpleNamespace(
            id="call_1",
            function=SimpleNamespace(
                name="search_docs",
                arguments=json.dumps({"query": "langgraph", "top_k": 3}),
            ),
        )
    ]
    _make_fake_litellm(monkeypatch, content=None, tool_calls=raw_calls)

    client = LiteLLMClient()
    result = await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "find docs"}],
        api_key="sk-test",
    )

    assert result.content == ""
    assert result.tool_calls == (
        LLMToolCall(id="call_1", name="search_docs", arguments={"query": "langgraph", "top_k": 3}),
    )


@pytest.mark.asyncio
async def test_acomplete_parses_dict_style_tool_calls_and_dict_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_calls = [
        {
            "id": "call_dict_1",
            "function": {
                "name": "get_weather",
                "arguments": {"city": "Istanbul", "unit": "c"},
            },
        },
        {
            "id": "call_dict_2",
            "function": {
                "name": "ping",
                "arguments": None,
            },
        },
        {
            "id": "call_skip",
            "function": {
                "name": "",
                "arguments": "{}",
            },
        },
    ]
    _make_fake_litellm(monkeypatch, content="checking", tool_calls=raw_calls)

    client = LiteLLMClient()
    result = await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "weather?"}],
    )

    assert result.content == "checking"
    assert result.tool_calls == (
        LLMToolCall(
            id="call_dict_1",
            name="get_weather",
            arguments={"city": "Istanbul", "unit": "c"},
        ),
        LLMToolCall(id="call_dict_2", name="ping", arguments={}),
    )


@pytest.mark.asyncio
async def test_acomplete_malformed_json_tool_call_arguments_fall_back_to_raw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_calls = [
        SimpleNamespace(
            id="call_bad_json",
            function=SimpleNamespace(name="broken_tool", arguments="{not-valid-json"),
        ),
        SimpleNamespace(
            id="call_non_dict_json",
            function=SimpleNamespace(name="list_tool", arguments='["a", "b"]'),
        ),
    ]
    _make_fake_litellm(monkeypatch, content="", tool_calls=raw_calls)

    client = LiteLLMClient()
    result = await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "run"}],
    )

    assert result.tool_calls == (
        LLMToolCall(
            id="call_bad_json",
            name="broken_tool",
            arguments={"_raw": "{not-valid-json"},
        ),
        LLMToolCall(
            id="call_non_dict_json",
            name="list_tool",
            arguments={"_raw": '["a", "b"]'},
        ),
    )


@pytest.mark.asyncio
async def test_acomplete_omits_tools_and_tool_choice_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _make_fake_litellm(monkeypatch, content="plain reply")

    client = LiteLLMClient()
    await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hi"}],
    )

    assert len(captured) == 1
    assert "tools" not in captured[0]
    assert "tool_choice" not in captured[0]


@pytest.mark.asyncio
async def test_acomplete_forwards_tools_and_tool_choice_when_provided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _make_fake_litellm(monkeypatch, content="")
    tools = [
        {
            "type": "function",
            "function": {
                "name": "lookup_user",
                "description": "Look up a user by ID",
                "parameters": {
                    "type": "object",
                    "properties": {"user_id": {"type": "string"}},
                    "required": ["user_id"],
                },
            },
        }
    ]
    tool_choice = "auto"

    client = LiteLLMClient()
    await client.acomplete(
        provider="openai",
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "who is u1?"}],
        tools=tools,
        tool_choice=tool_choice,
    )

    assert len(captured) == 1
    assert captured[0]["tools"] == tools
    assert captured[0]["tool_choice"] == "auto"
