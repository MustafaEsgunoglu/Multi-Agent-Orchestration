"""LangGraph node executor factories for every canonical WorkflowNode type."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from langgraph.types import interrupt

from app.engine.llm import LiteLLMClient, LLMClient
from app.engine.mcp_client import DynamicToolSpec, dynamic_tool_to_openai_schema
from app.engine.state import CostLimitExceededError, WorkflowState
from app.rag.retriever import RetrievedChunk
from app.schemas.workflow import (
    AgentNode,
    EndNode,
    HumanApprovalNode,
    RouterNode,
    StartNode,
    SupervisorNode,
    ToolNode,
)

ApiKeyResolver = Callable[[UUID | None], Awaitable[str | None]]
ToolExecutor = Callable[[ToolNode, WorkflowState], Awaitable[dict[str, Any]]]
RagRetriever = Callable[[str, int, list[UUID]], Awaitable[list[RetrievedChunk]]]


async def _noop_api_key_resolver(_api_key_id: UUID | None) -> str | None:
    return None


class AgentToolProvider(Protocol):
    async def list_tools(
        self,
        mcp_server_ids: list[UUID],
        allowed_tool_names: list[str] | None = None,
    ) -> list[DynamicToolSpec]: ...

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]: ...


@dataclass(slots=True)
class ExecutionRuntime:
    """Per-run execution dependencies injected into compiled LangGraph nodes."""

    tenant_id: UUID
    workspace_id: UUID
    llm_client: LLMClient = field(default_factory=LiteLLMClient)
    api_key_resolver: ApiKeyResolver = _noop_api_key_resolver
    tool_executor: ToolExecutor | None = None
    rag_retriever: RagRetriever | None = None
    agent_tool_provider: AgentToolProvider | None = None
    max_tool_iterations: int = 8
    max_cost_usd: float | None = None


def _format_rag_context(hits: list[RetrievedChunk]) -> str:
    return "\n\n---\n\n".join(
        f"[Source: {hit.filename} (chunk {hit.chunk_index})]\n{hit.content}"
        for hit in hits
    )


def _check_cost_guardrail(state: WorkflowState, runtime: ExecutionRuntime) -> None:
    if runtime.max_cost_usd is None:
        return
    current_cost = float(state.get("total_cost_usd", 0.0))
    if current_cost >= runtime.max_cost_usd:
        raise CostLimitExceededError(
            f"Execution halted: accumulated cost ${current_cost:.6f} reached "
            f"limit ${runtime.max_cost_usd:.6f}."
        )


def _match_route(raw_choice: str, options: list[str]) -> str:
    """Match an LLM routing response to an option: exact match first, then longest substring."""
    if raw_choice in options:
        return raw_choice
    for opt in sorted(options, key=len, reverse=True):
        if opt in raw_choice:
            return opt
    return options[0]


def _extract_initial_prompt(payload: dict[str, Any]) -> str:
    for key in ("prompt", "message", "query", "input", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return str(payload) if payload else ""


def _evaluate_simple_expression(expression: str, state: WorkflowState) -> bool:
    """Safe, eval-free expression evaluator for RouterNode expression mode.

    Supports:
    - `contains:<text>` (case-insensitive check against last_output)
    - `equals:<text>` (case-insensitive exact match against last_output)
    - `key==value` (checks state['input'][key] or state['context'][key])
    """
    expr = expression.strip()
    last_out = (state.get("last_output") or "").strip().lower()
    if expr.startswith("contains:"):
        needle = expr[len("contains:") :].strip().lower()
        return bool(needle) and needle in last_out
    if expr.startswith("equals:"):
        target = expr[len("equals:") :].strip().lower()
        return last_out == target
    if "==" in expr:
        key, expected = expr.split("==", 1)
        key = key.strip()
        expected = expected.strip().strip("\"'")
        actual = state.get("input", {}).get(key, state.get("context", {}).get(key))
        return str(actual) == expected
    return False


def build_start_node(node: StartNode) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        input_payload = state.get("input", {})
        prompt = _extract_initial_prompt(input_payload)
        raw_attachments = input_payload.get("attachments")
        attachments = (
            [a for a in raw_attachments if isinstance(a, dict)]
            if isinstance(raw_attachments, list)
            else []
        )

        doc_blocks: list[str] = []
        image_urls: list[str] = []
        for att in attachments:
            kind = att.get("kind")
            if kind == "document":
                extracted_text = att.get("extracted_text")
                if isinstance(extracted_text, str) and extracted_text.strip():
                    filename = str(att.get("filename") or "document")
                    page_count = att.get("page_count") or 1
                    doc_blocks.append(
                        f"[Attached Document: {filename} ({page_count} page(s))]\n{extracted_text}"
                    )
            elif kind == "image":
                data_url = att.get("data_url")
                if isinstance(data_url, str) and data_url.strip():
                    image_urls.append(data_url)

        prompt_parts = [p for p in (prompt, *doc_blocks) if p]
        effective_prompt = "\n\n".join(prompt_parts)

        if image_urls:
            user_content: str | list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": effective_prompt or "Analyze the attached image(s).",
                },
                *[
                    {"type": "image_url", "image_url": {"url": url}}
                    for url in image_urls
                ],
            ]
            messages: list[dict[str, Any]] = [
                {"role": "user", "content": user_content, "node_id": node.id}
            ]
        elif effective_prompt:
            messages = [
                {"role": "user", "content": effective_prompt, "node_id": node.id}
            ]
        else:
            messages = []

        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "attachments": attachments,
            "last_output": effective_prompt,
            "context": {**state.get("context", {}), node.id: effective_prompt},
            "messages": messages,
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": latency_ms,
                }
            ],
        }

    return execute


def build_end_node(node: EndNode) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        context = state.get("context", {})
        if node.data.output_mapping:
            final_output: dict[str, Any] = {
                out_key: context.get(src_key, state.get("last_output", ""))
                for out_key, src_key in node.data.output_mapping.items()
            }
        else:
            final_output = {"result": state.get("last_output", "")}

        artifacts = state.get("artifacts")
        if artifacts:
            final_output["artifacts"] = artifacts

        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "final_output": final_output,
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": latency_ms,
                }
            ],
        }

    return execute


def build_agent_node(
    node: AgentNode,
    runtime: ExecutionRuntime,
) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        _check_cost_guardrail(state, runtime)
        started = time.perf_counter()

        api_key = await runtime.api_key_resolver(node.data.api_key_id)
        rag_chunks_retrieved = 0
        system_prompt = node.data.system_prompt
        if node.data.rag_enabled and runtime.rag_retriever is not None:
            query = (state.get("last_output") or "").strip() or _extract_initial_prompt(
                state.get("input", {})
            )
            if query:
                hits = await runtime.rag_retriever(
                    query,
                    node.data.rag_top_k,
                    list(node.data.rag_collection_ids),
                )
                rag_chunks_retrieved = len(hits)
                if hits:
                    system_prompt = (
                        f"{system_prompt}\n\n"
                        "## Authorized Knowledge Base Context\n"
                        "Use the sources below to ground your answer and cite the source filenames when relevant.\n\n"
                        f"{_format_rag_context(hits)}"
                    )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt}
        ]
        for msg in state.get("messages", []):
            content = msg.get("content")
            if msg.get("role") in ("user", "assistant") and content:
                if isinstance(content, (list, str)):
                    messages.append({"role": msg["role"], "content": content})
                else:
                    messages.append({"role": msg["role"], "content": str(content)})
        if len(messages) == 1:
            messages.append({"role": "user", "content": state.get("last_output", "")})

        provider = runtime.agent_tool_provider
        openai_tools: list[dict[str, Any]] = []
        allowed_tool_names: set[str] = set()
        has_api_tools = bool(node.data.openapi_tools or node.data.http_tools)
        if has_api_tools and provider is not None:
            if not hasattr(provider, "list_agent_tools"):
                raise ValueError(
                    "Configured agent_tool_provider does not support OpenAPI/HTTP tools."
                )
            specs = await provider.list_agent_tools(
                list(node.data.mcp_server_ids),
                list(node.data.tool_ids) or None,
                openapi_tools=list(node.data.openapi_tools),
                http_tools=list(node.data.http_tools),
            )
            allowed_tool_names = {s.name for s in specs}
            openai_tools = [dynamic_tool_to_openai_schema(s) for s in specs]
        elif node.data.mcp_server_ids and provider is not None:
            specs = await provider.list_tools(
                list(node.data.mcp_server_ids),
                list(node.data.tool_ids) or None,
            )
            allowed_tool_names = {s.name for s in specs}
            openai_tools = [dynamic_tool_to_openai_schema(s) for s in specs]

        if has_api_tools and provider is not None and not openai_tools:
            # Without this guard the LLM would answer with no tools and could fabricate data.
            raise ValueError(
                f"Agent '{node.data.label}' has OpenAPI/HTTP tools configured but no callable "
                "operation was found. Check the spec URL and allowed operations."
            )
        if openai_tools:
            # Tools often need absolute dates; the LLM has no clock of its own.
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            messages[0]["content"] += f"\n\nCurrent date and time: {now}"

        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        estimated_cost = 0.0
        executed_tool_names: list[str] = []
        tool_loop_limit_reached = False
        final_content = ""

        base_cost = float(state.get("total_cost_usd", 0.0))
        extra_llm_kwargs: dict[str, Any] = {}
        if node.data.structured_output_schema:
            extra_llm_kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": f"{node.id}_output",
                    "schema": node.data.structured_output_schema,
                },
            }

        if not openai_tools or provider is None:
            result = await runtime.llm_client.acomplete(
                provider=node.data.provider,
                model=node.data.model,
                messages=messages,
                api_key=api_key,
                temperature=node.data.temperature,
                max_tokens=node.data.max_tokens,
                **extra_llm_kwargs,
            )
            final_content = result.content
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens
            total_tokens = result.total_tokens
            estimated_cost = round(result.estimated_cost_usd, 6)
        else:
            max_iters = max(1, runtime.max_tool_iterations)
            for _ in range(max_iters):
                _check_cost_guardrail(
                    {**state, "total_cost_usd": base_cost + estimated_cost},
                    runtime,
                )
                result = await runtime.llm_client.acomplete(
                    provider=node.data.provider,
                    model=node.data.model,
                    messages=messages,
                    api_key=api_key,
                    temperature=node.data.temperature,
                    max_tokens=node.data.max_tokens,
                    tools=openai_tools,
                )
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
                total_tokens += result.total_tokens
                estimated_cost = round(estimated_cost + result.estimated_cost_usd, 6)

                if not result.tool_calls:
                    final_content = result.content
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": result.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in result.tool_calls
                        ],
                    }
                )
                for tc in result.tool_calls:
                    if tc.name not in allowed_tool_names:
                        tool_res: dict[str, Any] = {
                            "error": f"Tool '{tc.name}' is not allowed for this agent."
                        }
                    else:
                        executed_tool_names.append(tc.name)
                        try:
                            tool_res = await provider.call_tool(tc.name, tc.arguments)
                        except Exception as exc:  # noqa: BLE001 — return tool error to LLM for recovery
                            tool_res = {"error": str(exc)}
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(tool_res, default=str),
                        }
                    )
            else:
                tool_loop_limit_reached = True
                _check_cost_guardrail(
                    {**state, "total_cost_usd": base_cost + estimated_cost},
                    runtime,
                )
                final_res = await runtime.llm_client.acomplete(
                    provider=node.data.provider,
                    model=node.data.model,
                    messages=messages,
                    api_key=api_key,
                    temperature=node.data.temperature,
                    max_tokens=node.data.max_tokens,
                    **extra_llm_kwargs,
                )
                prompt_tokens += final_res.prompt_tokens
                completion_tokens += final_res.completion_tokens
                total_tokens += final_res.total_tokens
                estimated_cost = round(estimated_cost + final_res.estimated_cost_usd, 6)
                final_content = final_res.content

        latency_ms = int((time.perf_counter() - started) * 1000)

        new_total_tokens = int(state.get("total_tokens", 0)) + total_tokens
        new_total_cost = round(base_cost + estimated_cost, 6)

        metric: dict[str, Any] = {
            "node_id": node.id,
            "node_type": node.type,
            "status": "completed",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "estimated_cost_usd": estimated_cost,
            "latency_ms": latency_ms,
            "rag_chunks_retrieved": rag_chunks_retrieved,
            "tool_calls_count": len(executed_tool_names),
            "tool_names": executed_tool_names,
        }
        if tool_loop_limit_reached:
            metric["tool_loop_limit_reached"] = True

        return {
            "last_output": final_content,
            "context": {**state.get("context", {}), node.id: final_content},
            "messages": [{"role": "assistant", "content": final_content, "node_id": node.id}],
            "total_tokens": new_total_tokens,
            "total_cost_usd": new_total_cost,
            "step_metrics": [metric],
        }

    return execute


def build_supervisor_node(
    node: SupervisorNode,
    runtime: ExecutionRuntime,
    candidate_routes: list[str],
) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        _check_cost_guardrail(state, runtime)
        started = time.perf_counter()

        options = list(dict.fromkeys([*node.data.managed_agent_ids, *candidate_routes]))
        if not options:
            return {"next_route": "FINISH"}

        if node.data.routing_strategy == "round_robin":
            visited = [
                m["node_id"]
                for m in state.get("step_metrics", [])
                if m.get("node_id") in options
            ]
            chosen = next((opt for opt in options if opt not in visited), options[-1])
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "next_route": chosen,
                "context": {**state.get("context", {}), node.id: chosen},
                "step_metrics": [
                    {
                        "node_id": node.id,
                        "node_type": node.type,
                        "status": "completed",
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "estimated_cost_usd": 0.0,
                        "latency_ms": latency_ms,
                    }
                ],
            }

        api_key = await runtime.api_key_resolver(node.data.api_key_id)
        routing_instruction = (
            f"{node.data.system_prompt}\n\n"
            f"Choose the single best next route from: {', '.join(options)}.\n"
            "Respond with ONLY the exact route key."
        )
        result = await runtime.llm_client.acomplete(
            provider=node.data.provider,
            model=node.data.model,
            messages=[
                {"role": "system", "content": routing_instruction},
                {"role": "user", "content": state.get("last_output", "")},
            ],
            api_key=api_key,
            temperature=0.0,
            max_tokens=64,
        )
        raw_choice = result.content.strip()
        chosen = _match_route(raw_choice, options)
        latency_ms = int((time.perf_counter() - started) * 1000)

        return {
            "next_route": chosen,
            "context": {**state.get("context", {}), node.id: chosen},
            "total_tokens": int(state.get("total_tokens", 0)) + result.total_tokens,
            "total_cost_usd": round(
                float(state.get("total_cost_usd", 0.0)) + result.estimated_cost_usd, 6
            ),
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "estimated_cost_usd": result.estimated_cost_usd,
                    "latency_ms": latency_ms,
                }
            ],
        }

    return execute


def build_router_node(
    node: RouterNode,
    runtime: ExecutionRuntime,
    fallback_routes: list[str],
) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        _check_cost_guardrail(state, runtime)
        started = time.perf_counter()

        route_keys = [r.key for r in node.data.routes] or fallback_routes
        if not route_keys:
            return {"next_route": "default"}

        if node.data.mode == "expression":
            chosen = route_keys[0]
            for route in node.data.routes:
                if route.expression and _evaluate_simple_expression(route.expression, state):
                    chosen = route.key
                    break
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "next_route": chosen,
                "context": {**state.get("context", {}), node.id: chosen},
                "step_metrics": [
                    {
                        "node_id": node.id,
                        "node_type": node.type,
                        "status": "completed",
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "estimated_cost_usd": 0.0,
                        "latency_ms": latency_ms,
                    }
                ],
            }

        api_key = await runtime.api_key_resolver(node.data.api_key_id)
        routes_desc = "\n".join(f"- {r.key}: {r.description}" for r in node.data.routes)
        result = await runtime.llm_client.acomplete(
            provider=node.data.provider,
            model=node.data.model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Classify the input into exactly one of the following route keys:\n"
                        f"{routes_desc}\nRespond with ONLY the route key."
                    ),
                },
                {"role": "user", "content": state.get("last_output", "")},
            ],
            api_key=api_key,
            temperature=0.0,
            max_tokens=32,
        )
        raw_choice = result.content.strip()
        chosen = _match_route(raw_choice, route_keys)
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "next_route": chosen,
            "context": {**state.get("context", {}), node.id: chosen},
            "total_tokens": int(state.get("total_tokens", 0)) + result.total_tokens,
            "total_cost_usd": round(
                float(state.get("total_cost_usd", 0.0)) + result.estimated_cost_usd, 6
            ),
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "estimated_cost_usd": result.estimated_cost_usd,
                    "latency_ms": latency_ms,
                }
            ],
        }

    return execute


def build_tool_node(
    node: ToolNode,
    runtime: ExecutionRuntime,
) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        if node.data.tool_kind == "image":
            _check_cost_guardrail(state, runtime)
        started = time.perf_counter()
        rag_chunks_retrieved = 0
        if runtime.tool_executor is not None:
            tool_result = await runtime.tool_executor(node, state)
            if node.data.tool_kind == "rag" and isinstance(tool_result, dict):
                rag_chunks_retrieved = int(tool_result.get("chunk_count", 0) or 0)
        elif node.data.tool_kind == "rag" and runtime.rag_retriever is not None:
            query = str(
                node.data.static_params.get("query")
                or state.get("last_output", "")
                or _extract_initial_prompt(state.get("input", {}))
            ).strip()
            hits = (
                await runtime.rag_retriever(
                    query,
                    node.data.rag_top_k,
                    list(node.data.rag_collection_ids),
                )
                if query
                else []
            )
            rag_chunks_retrieved = len(hits)
            formatted = (
                _format_rag_context(hits)
                if hits
                else "No matching documents found in authorized collections."
            )
            tool_result = {
                "tool_kind": "rag",
                "chunk_count": len(hits),
                "chunks": [
                    {
                        "document_id": str(h.document_id),
                        "collection_id": str(h.collection_id) if h.collection_id else None,
                        "filename": h.filename,
                        "chunk_index": h.chunk_index,
                        "content": h.content,
                        "score": h.score,
                    }
                    for h in hits
                ],
                "output": formatted,
            }
        else:
            tool_result = {
                "tool_kind": node.data.tool_kind,
                "operation": node.data.operation_name,
                "status": "no_executor_bound",
            }
        output_text = str(tool_result.get("output", tool_result))
        estimated_cost = 0.0
        if node.data.tool_kind == "image" and isinstance(tool_result, dict):
            estimated_cost = round(float(tool_result.get("estimated_cost_usd", 0.0) or 0.0), 6)
        latency_ms = int((time.perf_counter() - started) * 1000)
        result_state: dict[str, Any] = {
            "last_output": output_text,
            "context": {**state.get("context", {}), node.id: tool_result},
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "estimated_cost_usd": estimated_cost,
                    "latency_ms": latency_ms,
                    "rag_chunks_retrieved": rag_chunks_retrieved,
                }
            ],
        }
        if output_text:
            result_state["messages"] = [
                {"role": "assistant", "content": f"[Tool {node.id} output]\n{output_text}"}
            ]
        if estimated_cost > 0:
            result_state["total_cost_usd"] = round(
                float(state.get("total_cost_usd", 0.0)) + estimated_cost, 6
            )
        if isinstance(tool_result, dict) and isinstance(tool_result.get("artifacts"), list) and tool_result["artifacts"]:
            result_state["artifacts"] = tool_result["artifacts"]
        return result_state

    return execute


def build_human_approval_node(
    node: HumanApprovalNode,
) -> Callable[[WorkflowState], Awaitable[dict[str, Any]]]:
    async def execute(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        decision_payload = interrupt(
            {
                "node_id": node.id,
                "label": node.data.label,
                "prompt_message": node.data.prompt_message,
                "allowed_actions": node.data.allowed_actions,
                "last_output": state.get("last_output", ""),
            }
        )

        if isinstance(decision_payload, dict):
            action = str(decision_payload.get("action", "approve"))
            edited_output = decision_payload.get("edited_output")
        else:
            action = str(decision_payload)
            edited_output = None

        if action not in node.data.allowed_actions:
            action = node.data.allowed_actions[0]

        next_output = (
            str(edited_output)
            if action == "edit" and edited_output is not None
            else state.get("last_output", "")
        )
        messages: list[dict[str, Any]] = []
        if action == "edit" and edited_output is not None and str(edited_output):
            messages.append(
                {
                    "role": "user",
                    "content": f"[Human edited output at {node.id}]\n{edited_output}",
                }
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        result_state: dict[str, Any] = {
            "human_decision": action,
            "next_route": action,
            "last_output": next_output,
            "context": {**state.get("context", {}), node.id: {"action": action, "output": next_output}},
            "step_metrics": [
                {
                    "node_id": node.id,
                    "node_type": node.type,
                    "status": "completed",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": latency_ms,
                }
            ],
        }
        if messages:
            result_state["messages"] = messages
        return result_state

    return execute
