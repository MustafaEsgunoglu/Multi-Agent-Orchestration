"""Tests for canonical WorkflowDefinition schema & execution guardrails."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.workflow import (
    AgentHttpToolSpec,
    AgentNodeData,
    AgentOpenApiToolBinding,
    ToolNodeData,
    WorkflowDefinition,
)


def _sample_multi_agent_workflow() -> dict:
    return {
        "schema_version": "1.0",
        "execution_config": {"recursion_limit": 25, "timeout_seconds": 180},
        "nodes": [
            {
                "id": "start_1",
                "type": "start",
                "position": {"x": 0, "y": 100},
                "data": {"label": "Start"},
            },
            {
                "id": "sup_1",
                "type": "supervisor",
                "position": {"x": 240, "y": 100},
                "data": {
                    "label": "Lead Supervisor",
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "managed_agent_ids": ["agent_research"],
                },
            },
            {
                "id": "agent_research",
                "type": "agent",
                "position": {"x": 480, "y": 100},
                "data": {
                    "label": "Research Agent",
                    "provider": "anthropic",
                    "model": "claude-3-5-sonnet-20241022",
                    "rag_enabled": True,
                    "rag_top_k": 5,
                },
            },
            {
                "id": "hitl_1",
                "type": "human_approval",
                "position": {"x": 720, "y": 100},
                "data": {"label": "Manager Approval"},
            },
            {
                "id": "end_1",
                "type": "end",
                "position": {"x": 960, "y": 100},
                "data": {"label": "End"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start_1", "target": "sup_1"},
            {"id": "e2", "source": "sup_1", "target": "agent_research"},
            {"id": "e3", "source": "agent_research", "target": "hitl_1"},
            {"id": "e4", "source": "hitl_1", "target": "end_1", "condition": "approve"},
        ],
    }


def test_valid_multi_agent_workflow_parses() -> None:
    wf = WorkflowDefinition.model_validate(_sample_multi_agent_workflow())
    assert wf.execution_config.recursion_limit == 25
    assert len(wf.nodes) == 5
    assert len(wf.edges) == 4


def test_recursion_limit_above_50_is_rejected() -> None:
    raw = _sample_multi_agent_workflow()
    raw["execution_config"]["recursion_limit"] = 51
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(raw)


def test_dangling_edge_target_is_rejected() -> None:
    raw = _sample_multi_agent_workflow()
    raw["edges"].append({"id": "e_bad", "source": "sup_1", "target": "non_existent"})
    with pytest.raises(ValidationError, match="unknown target node"):
        WorkflowDefinition.model_validate(raw)


def test_duplicate_node_ids_are_rejected() -> None:
    raw = _sample_multi_agent_workflow()
    raw["nodes"].append(raw["nodes"][-1])
    with pytest.raises(ValidationError, match="Duplicate node id"):
        WorkflowDefinition.model_validate(raw)


def test_missing_start_node_is_rejected() -> None:
    raw = _sample_multi_agent_workflow()
    raw["nodes"] = [n for n in raw["nodes"] if n["type"] != "start"]
    raw["edges"] = [e for e in raw["edges"] if e["source"] != "start_1"]
    with pytest.raises(ValidationError, match="exactly one 'start' node"):
        WorkflowDefinition.model_validate(raw)


def test_self_loop_is_rejected() -> None:
    raw = _sample_multi_agent_workflow()
    raw["edges"].append({"id": "e_loop", "source": "agent_research", "target": "agent_research"})
    with pytest.raises(ValidationError, match="self-loop"):
        WorkflowDefinition.model_validate(raw)


def test_tool_node_data_auth_fields_defaults_and_custom_values() -> None:
    default_data = ToolNodeData(label="HTTP Call", tool_kind="http")
    assert default_data.auth_api_key_id is None
    assert default_data.auth_header_name == "Authorization"
    assert default_data.auth_scheme == "bearer"

    key_id = uuid4()
    custom_data = ToolNodeData(
        label="Authed HTTP",
        tool_kind="http",
        auth_api_key_id=key_id,
        auth_header_name="X-API-Key",
        auth_scheme="raw",
    )
    assert custom_data.auth_api_key_id == key_id
    assert custom_data.auth_header_name == "X-API-Key"
    assert custom_data.auth_scheme == "raw"

    none_scheme = ToolNodeData(
        label="No Auth",
        tool_kind="openapi",
        auth_api_key_id=key_id,
        auth_scheme="none",
    )
    assert none_scheme.auth_scheme == "none"

    with pytest.raises(ValidationError):
        ToolNodeData(label="Bad Scheme", tool_kind="http", auth_scheme="basic")  # type: ignore[arg-type]


def test_agent_node_defaults_openapi_and_http_tools_to_empty() -> None:
    wf = WorkflowDefinition.model_validate(_sample_multi_agent_workflow())
    agent = next(node for node in wf.nodes if node.id == "agent_research")
    assert agent.type == "agent"
    assert agent.data.openapi_tools == []
    assert agent.data.http_tools == []


def test_agent_node_valid_openapi_and_http_tools() -> None:
    key_id = uuid4()
    raw = _sample_multi_agent_workflow()
    agent_node = next(node for node in raw["nodes"] if node["id"] == "agent_research")
    agent_node["data"]["openapi_tools"] = [
        {
            "spec_url": "https://api.example.com/openapi.json",
            "auth_api_key_id": str(key_id),
        }
    ]
    agent_node["data"]["http_tools"] = [
        {
            "name": "get_user_by_id",
            "description": "Fetch a user record by ID",
            "url": "https://api.example.com/users/{id}",
            "headers": {"X-Trace": "1"},
            "auth_api_key_id": str(key_id),
            "auth_header_name": "X-API-Key",
            "auth_scheme": "raw",
        }
    ]

    wf = WorkflowDefinition.model_validate(raw)
    agent = next(node for node in wf.nodes if node.id == "agent_research")
    assert agent.type == "agent"

    assert len(agent.data.openapi_tools) == 1
    oa = agent.data.openapi_tools[0]
    assert oa.spec_url == "https://api.example.com/openapi.json"
    assert oa.auth_api_key_id == key_id
    assert oa.auth_header_name == "Authorization"
    assert oa.auth_scheme == "bearer"
    assert oa.allowed_operations == []

    assert len(agent.data.http_tools) == 1
    ht = agent.data.http_tools[0]
    assert ht.name == "get_user_by_id"
    assert ht.description == "Fetch a user record by ID"
    assert ht.method == "GET"
    assert ht.url == "https://api.example.com/users/{id}"
    assert ht.headers == {"X-Trace": "1"}
    assert ht.auth_api_key_id == key_id
    assert ht.auth_header_name == "X-API-Key"
    assert ht.auth_scheme == "raw"
    assert ht.parameters_schema == {"type": "object", "properties": {}}


def test_agent_node_invalid_http_tool_name_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentNodeData(
            label="Bad Tool Name Agent",
            http_tools=[
                {
                    "name": "get user!",
                    "description": "Invalid name with space and symbol",
                    "url": "https://api.example.com/users",
                }
            ],
        )


def test_agent_node_unsupported_http_tool_method_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentNodeData(
            label="Bad Method Agent",
            http_tools=[
                {
                    "name": "trace_users",
                    "description": "Unsupported HTTP method",
                    "method": "TRACE",
                    "url": "https://api.example.com/users",
                }
            ],
        )


def test_oauth_connection_id_defaults_to_none() -> None:
    tool_data = ToolNodeData(label="HTTP Call", tool_kind="http")
    assert tool_data.oauth_connection_id is None

    oa_binding = AgentOpenApiToolBinding(spec_url="https://api.example.com/openapi.json")
    assert oa_binding.oauth_connection_id is None

    http_spec = AgentHttpToolSpec(
        name="fetch_items",
        description="Fetch items from API",
        url="https://api.example.com/items",
    )
    assert http_spec.oauth_connection_id is None


def test_oauth_connection_id_accepts_valid_uuid() -> None:
    conn_id = uuid4()

    tool_data = ToolNodeData(
        label="OAuth HTTP Call",
        tool_kind="http",
        oauth_connection_id=str(conn_id),  # type: ignore[arg-type]
    )
    assert tool_data.oauth_connection_id == conn_id

    oa_binding = AgentOpenApiToolBinding(
        spec_url="https://api.example.com/openapi.json",
        oauth_connection_id=conn_id,
    )
    assert oa_binding.oauth_connection_id == conn_id

    http_spec = AgentHttpToolSpec(
        name="fetch_items",
        description="Fetch items from API",
        url="https://api.example.com/items",
        oauth_connection_id=str(conn_id),  # type: ignore[arg-type]
    )
    assert http_spec.oauth_connection_id == conn_id


def test_oauth_connection_id_rejects_invalid_uuid() -> None:
    with pytest.raises(ValidationError):
        ToolNodeData(
            label="Bad OAuth Tool",
            tool_kind="http",
            oauth_connection_id="not-a-uuid",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        AgentOpenApiToolBinding(
            spec_url="https://api.example.com/openapi.json",
            oauth_connection_id="not-a-uuid",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        AgentHttpToolSpec(
            name="fetch_items",
            description="Fetch items from API",
            url="https://api.example.com/items",
            oauth_connection_id="not-a-uuid",  # type: ignore[arg-type]
        )
