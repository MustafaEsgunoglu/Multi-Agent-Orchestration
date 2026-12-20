"""Prompt-to-Workflow AI Copilot meta-agent generating canonical WorkflowDefinition JSON."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError

from app.db.models import NodePool
from app.engine.llm import LiteLLMClient, LLMClient
from app.rag.catalog import CatalogMatch
from app.schemas.workflow import AgentNode, ToolNode, WorkflowDefinition

COPILOT_SYSTEM_PROMPT = """You are an expert Multi-Agent Workflow Architect.
Given a user's natural language goal, produce a valid JSON object matching the canonical WorkflowDefinition schema.

STRICT RULES:
1. Return ONLY valid JSON.
2. Any generated "workflow" object MUST have:
   - "schema_version": "1.0"
   - "execution_config": {"recursion_limit": 25, "timeout_seconds": 300} (recursion_limit MUST be between 1 and 50)
   - "nodes": list of nodes, each with {"id", "type", "position": {"x", "y"}, "data": {...}, "pool_node_id" (optional UUID)}
     Allowed node types: "start", "end", "supervisor", "agent", "tool", "router", "human_approval".
     MUST contain EXACTLY ONE "start" node and AT LEAST ONE "end" node.
     Node IDs must match ^[a-zA-Z0-9_-]+$ and be unique.
   - "edges": list of {"id", "source", "target", "condition" (optional)}
     No dangling edges, no self-loops, no edges targeting "start", no edges originating from "end".
3. Arrange node positions left-to-right cleanly (x increments by ~240, y spaced by ~140 for branches).
4. Node integration fields:
   - "agent" node `data`:
     - `mcp_server_ids`: list of UUIDs
     - `tool_ids`: list of strings
     - `openapi_tools`: list of `{"spec_url", "allowed_operations", "auth_api_key_id", "oauth_connection_id", "auth_header_name", "auth_scheme"}`
     - `http_tools`: list of `{"name", "description", "method", "url", "headers", "parameters_schema", "auth_api_key_id", "oauth_connection_id", "auth_header_name", "auth_scheme"}`
   - "tool" node `data`:
     - `tool_kind`: `"mcp" | "openapi" | "rag" | "http" | "image"`
     - `mcp_server_id`: optional UUID
     - `openapi_spec_url`: optional string
     - `operation_name`: optional string
     - `oauth_connection_id`: optional UUID
     - `static_params`: dict supporting template tokens `{{last_output}}`, `{{input.*}}`, `{{context.*}}` (for `http`: `url`, `method`, `headers`, `params`, `body`).
5. STRICT INTEGRATION ID RULE: ONLY reference `mcp_server_id` / `mcp_server_ids` listed in "Available MCP Servers" and `oauth_connection_id` listed in "Available OAuth2 Connections". NEVER invent UUIDs.
"""


class CopilotGenerationError(RuntimeError):
    """Raised when the Copilot cannot produce a valid WorkflowDefinition within retries."""


@dataclass(frozen=True, slots=True)
class ReusedWorkflowInfo:
    id: UUID
    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class ReusedPoolNodeInfo:
    pool_node_id: UUID
    canvas_node_id: str
    name: str
    node_type: str


@dataclass(frozen=True, slots=True)
class AvailableMcpServer:
    id: UUID
    name: str
    transport: str
    has_oauth: bool = False


@dataclass(frozen=True, slots=True)
class AvailableOAuthConnection:
    id: UUID
    name: str
    provider: str
    status: str
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CopilotResult:
    action: Literal["reuse_workflow", "generate_workflow"] = "generate_workflow"
    workflow: WorkflowDefinition | None = None
    explanation: str = ""
    reused_workflow: ReusedWorkflowInfo | None = None
    reused_pool_nodes: list[ReusedPoolNodeInfo] = field(default_factory=list)
    attempts: int = 1
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0


def _build_system_prompt(*, allow_workflow_reuse: bool, has_pool_nodes: bool) -> str:
    sections = [COPILOT_SYSTEM_PROMPT.rstrip()]
    if allow_workflow_reuse:
        sections.append(
            "RESPONSE ACTIONS:\n"
            '- Reuse-first rule: Inspect "Available Existing Workflows". If an existing workflow '
            "satisfies the user's goal, reuse it by returning ONLY:\n"
            '  {"action": "reuse_workflow", "reused_workflow_id": "<uuid>", "explanation": "..."}\n'
            "- Otherwise, generate a new workflow by returning ONLY:\n"
            '  {"action": "generate_workflow", "explanation": "...", "workflow": {...}}'
        )
    else:
        sections.append(
            "RESPONSE FORMAT:\n"
            "Return ONLY valid JSON with these top-level keys:\n"
            '  {"action": "generate_workflow", "explanation": "...", "workflow": {...}}'
        )

    if has_pool_nodes:
        sections.append(
            "POOL NODE REUSE:\n"
            'Inspect "Available Pool Nodes". Whenever a node in your generated workflow matches '
            "an available pool node's role and node type, reuse it by setting "
            '"pool_node_id": "<uuid>" on that node (and ensure the node "type" matches the pool node).'
        )

    return "\n\n".join(sections)


def _format_catalog_workflows(catalog_workflows: list[CatalogMatch]) -> str:
    lines = ["Available Existing Workflows:"]
    for match in catalog_workflows:
        lines.append(f"- ID: {match.entity_id} | Name: {match.title}")
        for line in match.summary_text.splitlines():
            lines.append(f"  {line}")
    return "\n".join(lines)


def _format_catalog_pool_nodes(catalog_pool_nodes: list[CatalogMatch]) -> str:
    lines = ["Available Pool Nodes:"]
    for match in catalog_pool_nodes:
        node_type = match.metadata.get("node_type", "unknown")
        lines.append(f"- ID: {match.entity_id} | Type: {node_type} | Name: {match.title}")
        for line in match.summary_text.splitlines():
            lines.append(f"  {line}")
    return "\n".join(lines)


def _format_mcp_servers(servers: list[AvailableMcpServer]) -> str:
    lines = ["Available MCP Servers:"]
    for srv in servers:
        oauth_note = " | OAuth2: yes" if srv.has_oauth else ""
        lines.append(
            f"- ID: {srv.id} | Name: {srv.name} | Transport: {srv.transport}{oauth_note}"
        )
    return "\n".join(lines)


def _format_oauth_connections(connections: list[AvailableOAuthConnection]) -> str:
    lines = ["Available OAuth2 Connections:"]
    for conn in connections:
        scopes = ", ".join(conn.scopes) if conn.scopes else "none"
        lines.append(
            f"- ID: {conn.id} | Name: {conn.name} | Provider: {conn.provider} "
            f"| Status: {conn.status} | Scopes: {scopes}"
        )
    return "\n".join(lines)


def _sanitize_integration_ids(
    workflow: WorkflowDefinition,
    *,
    valid_mcp_ids: set[UUID] | None,
    valid_oauth_ids: set[UUID] | None,
) -> None:
    """Strip hallucinated or out-of-workspace MCP and OAuth2 UUIDs."""
    for node in workflow.nodes:
        if isinstance(node, AgentNode):
            if valid_mcp_ids is not None:
                node.data.mcp_server_ids = [
                    mid for mid in node.data.mcp_server_ids if mid in valid_mcp_ids
                ]
            if valid_oauth_ids is not None:
                for openapi_tool in node.data.openapi_tools:
                    if (
                        openapi_tool.oauth_connection_id is not None
                        and openapi_tool.oauth_connection_id not in valid_oauth_ids
                    ):
                        openapi_tool.oauth_connection_id = None
                for http_tool in node.data.http_tools:
                    if (
                        http_tool.oauth_connection_id is not None
                        and http_tool.oauth_connection_id not in valid_oauth_ids
                    ):
                        http_tool.oauth_connection_id = None
        elif isinstance(node, ToolNode):
            if (
                valid_mcp_ids is not None
                and node.data.mcp_server_id is not None
                and node.data.mcp_server_id not in valid_mcp_ids
            ):
                node.data.mcp_server_id = None
            if (
                valid_oauth_ids is not None
                and node.data.oauth_connection_id is not None
                and node.data.oauth_connection_id not in valid_oauth_ids
            ):
                node.data.oauth_connection_id = None


def _extract_catalog_description(match: CatalogMatch) -> str | None:
    meta_desc = match.metadata.get("description")
    if isinstance(meta_desc, str) and meta_desc.strip():
        return meta_desc.strip()
    for line in match.summary_text.splitlines():
        if line.startswith("Description:"):
            extracted = line.split("Description:", 1)[1].strip()
            return extracted or None
    return None


def _hydrate_pool_nodes(
    workflow: WorkflowDefinition,
    pool_nodes_by_id: dict[UUID, NodePool] | None,
) -> list[ReusedPoolNodeInfo]:
    """Hydrate valid pool-backed nodes from canonical NodePool records and strip invalid IDs."""
    pool_lookup = pool_nodes_by_id or {}
    reused: list[ReusedPoolNodeInfo] = []

    for node in workflow.nodes:
        if node.pool_node_id is None:
            continue
        pool_node = pool_lookup.get(node.pool_node_id)
        if pool_node is not None and pool_node.node_type == node.type:
            existing_data = node.data.model_dump()
            merged_data = {**existing_data, **(pool_node.config or {})}
            if node.type == "supervisor":
                merged_data["managed_agent_ids"] = list(node.data.managed_agent_ids)
            node.data = node.data.__class__.model_validate(merged_data)
            reused.append(
                ReusedPoolNodeInfo(
                    pool_node_id=pool_node.id,
                    canvas_node_id=node.id,
                    name=pool_node.name,
                    node_type=pool_node.node_type,
                )
            )
        else:
            node.pool_node_id = None

    return reused


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from plain JSON or fenced ```json ... ``` blocks."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            cleaned = cleaned[first_brace : last_brace + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise TypeError("Copilot output must be a JSON object.")
    return parsed


async def generate_workflow_from_prompt(
    prompt: str,
    *,
    llm_client: LLMClient | None = None,
    provider: str = "openai",
    model: str = "gpt-4o-mini",
    api_key: str | None = None,
    existing_workflow: WorkflowDefinition | None = None,
    max_retries: int = 2,
    catalog_workflows: list[CatalogMatch] | None = None,
    catalog_pool_nodes: list[CatalogMatch] | None = None,
    pool_nodes_by_id: dict[UUID, NodePool] | None = None,
    available_mcp_servers: list[AvailableMcpServer] | None = None,
    available_oauth_connections: list[AvailableOAuthConnection] | None = None,
    force_new: bool = False,
) -> CopilotResult:
    """Generate or reuse a canonical WorkflowDefinition with pool hydration and retries."""
    client = llm_client or LiteLLMClient()
    available_workflows = list(catalog_workflows or [])
    available_pool_nodes = list(catalog_pool_nodes or [])
    valid_mcp_ids = (
        {srv.id for srv in available_mcp_servers}
        if available_mcp_servers is not None
        else None
    )
    valid_oauth_ids = (
        {conn.id for conn in available_oauth_connections}
        if available_oauth_connections is not None
        else None
    )
    allow_workflow_reuse = bool(available_workflows) and not force_new
    workflow_matches_by_id = {m.entity_id: m for m in available_workflows}

    system_prompt = _build_system_prompt(
        allow_workflow_reuse=allow_workflow_reuse,
        has_pool_nodes=bool(available_pool_nodes),
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]

    user_parts = [f"Goal:\n{prompt}"]
    if allow_workflow_reuse:
        user_parts.append(_format_catalog_workflows(available_workflows))
    if available_pool_nodes:
        user_parts.append(_format_catalog_pool_nodes(available_pool_nodes))
    if available_mcp_servers:
        user_parts.append(_format_mcp_servers(available_mcp_servers))
    if available_oauth_connections:
        user_parts.append(_format_oauth_connections(available_oauth_connections))
    if existing_workflow is not None:
        user_parts.append(
            f"Existing WorkflowDefinition JSON to modify:\n{existing_workflow.model_dump_json()}"
        )
    messages.append({"role": "user", "content": "\n\n".join(user_parts)})

    total_tokens = 0
    total_cost = 0.0
    last_error = ""

    for attempt in range(1, max_retries + 2):
        response = await client.acomplete(
            provider=provider,
            model=model,
            messages=messages,
            api_key=api_key,
            temperature=0.1,
            max_tokens=4096,
        )
        total_tokens += response.total_tokens
        total_cost = round(total_cost + response.estimated_cost_usd, 6)

        try:
            parsed = _extract_json_object(response.content)
            action = parsed.get("action")
            if action is None and ("workflow" in parsed or "nodes" in parsed):
                action = "generate_workflow"

            if action == "reuse_workflow":
                if force_new or not available_workflows:
                    raise ValueError("reuse_workflow is disabled; generate a new workflow instead.")
                raw_reused_id = parsed.get("reused_workflow_id", "")
                try:
                    reused_id = UUID(str(raw_reused_id))
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"Invalid reused_workflow_id: {raw_reused_id!r}") from exc
                matched = workflow_matches_by_id.get(reused_id)
                if matched is None:
                    raise ValueError(
                        f"reused_workflow_id '{reused_id}' was not found in Available Existing Workflows."
                    )
                explanation = str(
                    parsed.get("explanation") or f"Reused existing workflow '{matched.title}'."
                )
                return CopilotResult(
                    action="reuse_workflow",
                    workflow=None,
                    explanation=explanation,
                    reused_workflow=ReusedWorkflowInfo(
                        id=matched.entity_id,
                        name=matched.title,
                        description=_extract_catalog_description(matched),
                    ),
                    reused_pool_nodes=[],
                    attempts=attempt,
                    total_tokens=total_tokens,
                    estimated_cost_usd=total_cost,
                )

            if action != "generate_workflow":
                raise ValueError(
                    f"Unsupported copilot action {action!r}. Expected 'generate_workflow'"
                    + (" or 'reuse_workflow'." if allow_workflow_reuse else ".")
                )

            raw_workflow = parsed.get("workflow", parsed)
            workflow = WorkflowDefinition.model_validate(raw_workflow)
            reused_pool_nodes = _hydrate_pool_nodes(workflow, pool_nodes_by_id)
            _sanitize_integration_ids(
                workflow,
                valid_mcp_ids=valid_mcp_ids,
                valid_oauth_ids=valid_oauth_ids,
            )
            explanation = str(
                parsed.get("explanation") or "Generated multi-agent workflow from prompt."
            )
            return CopilotResult(
                action="generate_workflow",
                workflow=workflow,
                explanation=explanation,
                reused_workflow=None,
                reused_pool_nodes=reused_pool_nodes,
                attempts=attempt,
                total_tokens=total_tokens,
                estimated_cost_usd=total_cost,
            )
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as exc:
            last_error = str(exc)
            messages.append({"role": "assistant", "content": response.content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Your previous JSON failed validation:\n"
                        f"{last_error}\n\n"
                        "Fix all issues and return ONLY the corrected JSON object."
                    ),
                }
            )

    raise CopilotGenerationError(
        f"Failed to generate a valid WorkflowDefinition after {max_retries + 1} attempts: "
        f"{last_error}"
    )
