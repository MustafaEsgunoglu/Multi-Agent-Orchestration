"""Tests for live scoped RAG retrieval inside AgentNode and ToolNode."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from app.engine.llm import LLMCallResult
from app.engine.nodes import ExecutionRuntime, build_agent_node, build_tool_node
from app.rag.retriever import RetrievedChunk
from app.schemas.workflow import AgentNode, ToolNode


class CapturingLLMClient:
    def __init__(self, reply: str = "Grounded answer") -> None:
        self._reply = reply
        self.calls: list[list[dict[str, str]]] = []

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, str]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMCallResult:
        self.calls.append(messages)
        return LLMCallResult(
            content=self._reply,
            model=f"{provider}/{model}",
            prompt_tokens=120,
            completion_tokens=40,
            total_tokens=160,
            estimated_cost_usd=0.001,
        )


class RecordingRagRetriever:
    def __init__(self, hits: list[RetrievedChunk] | None = None) -> None:
        self._hits = list(hits or [])
        self.calls: list[tuple[str, int, list[UUID]]] = []

    async def __call__(
        self,
        query: str,
        top_k: int,
        collection_ids: list[UUID],
    ) -> list[RetrievedChunk]:
        self.calls.append((query, top_k, collection_ids))
        return list(self._hits)


def _sample_chunk(collection_id: UUID | None = None) -> RetrievedChunk:
    return RetrievedChunk(
        document_id=uuid4(),
        collection_id=collection_id,
        filename="policy.pdf",
        chunk_index=0,
        content="Refunds are allowed within 30 days of purchase.",
        score=0.92,
    )


@pytest.mark.asyncio
async def test_agent_node_with_scoped_rag_injects_context_and_records_metric() -> None:
    col_a = uuid4()
    llm = CapturingLLMClient()
    retriever = RecordingRagRetriever([_sample_chunk(col_a)])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        rag_retriever=retriever,
    )
    node = AgentNode(
        id="agent_1",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "Support Agent",
            "system_prompt": "You are a helpful support agent.",
            "rag_enabled": True,
            "rag_top_k": 4,
            "rag_collection_ids": [col_a],
        },
    )

    execute = build_agent_node(node, runtime)
    result = await execute(
        {
            "input": {"prompt": "What is the refund window?"},
            "last_output": "What is the refund window?",
            "messages": [{"role": "user", "content": "What is the refund window?"}],
            "context": {},
        }
    )

    assert retriever.calls == [("What is the refund window?", 4, [col_a])]
    assert len(llm.calls) == 1
    system_msg = llm.calls[0][0]
    assert system_msg["role"] == "system"
    assert "[Source: policy.pdf (chunk 0)]" in system_msg["content"]
    assert "Refunds are allowed within 30 days of purchase." in system_msg["content"]
    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 1


@pytest.mark.asyncio
async def test_agent_node_with_rag_disabled_skips_retriever() -> None:
    llm = CapturingLLMClient()
    retriever = RecordingRagRetriever([_sample_chunk()])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        rag_retriever=retriever,
    )
    node = AgentNode(
        id="agent_no_rag",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "No RAG Agent",
            "system_prompt": "Plain prompt.",
            "rag_enabled": False,
        },
    )

    execute = build_agent_node(node, runtime)
    result = await execute(
        {
            "input": {"prompt": "Hello"},
            "last_output": "Hello",
            "messages": [],
            "context": {},
        }
    )

    assert retriever.calls == []
    assert llm.calls[0][0]["content"] == "Plain prompt."
    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 0


@pytest.mark.asyncio
async def test_agent_node_with_empty_collection_ids_searches_workspace_wide() -> None:
    llm = CapturingLLMClient()
    retriever = RecordingRagRetriever([_sample_chunk(None)])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=llm,
        rag_retriever=retriever,
    )
    node = AgentNode(
        id="agent_wide",
        type="agent",
        position={"x": 0, "y": 0},
        data={
            "label": "Wide RAG Agent",
            "rag_enabled": True,
            "rag_top_k": 5,
            "rag_collection_ids": [],
        },
    )

    execute = build_agent_node(node, runtime)
    result = await execute(
        {
            "input": {"prompt": "Search everywhere"},
            "last_output": "",
            "messages": [],
            "context": {},
        }
    )

    assert retriever.calls == [("Search everywhere", 5, [])]
    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 1


@pytest.mark.asyncio
async def test_tool_node_rag_formats_sources_and_stores_structured_chunks() -> None:
    col_a = uuid4()
    hit = _sample_chunk(col_a)
    retriever = RecordingRagRetriever([hit])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        rag_retriever=retriever,
    )
    node = ToolNode(
        id="rag_tool",
        type="tool",
        position={"x": 0, "y": 0},
        data={
            "label": "KB Lookup",
            "tool_kind": "rag",
            "rag_collection_ids": [col_a],
            "rag_top_k": 3,
        },
    )

    execute = build_tool_node(node, runtime)
    result = await execute(
        {
            "input": {},
            "last_output": "refund policy",
            "context": {},
        }
    )

    assert retriever.calls == [("refund policy", 3, [col_a])]
    assert "[Source: policy.pdf (chunk 0)]" in result["last_output"]
    tool_ctx = result["context"]["rag_tool"]
    assert tool_ctx["tool_kind"] == "rag"
    assert tool_ctx["chunk_count"] == 1
    assert tool_ctx["chunks"] == [
        {
            "document_id": str(hit.document_id),
            "collection_id": str(col_a),
            "filename": "policy.pdf",
            "chunk_index": 0,
            "content": hit.content,
            "score": hit.score,
        }
    ]
    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 1


@pytest.mark.asyncio
async def test_tool_node_rag_prefers_static_query_over_last_output() -> None:
    retriever = RecordingRagRetriever([])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        rag_retriever=retriever,
    )
    node = ToolNode(
        id="rag_static",
        type="tool",
        position={"x": 0, "y": 0},
        data={
            "label": "Static KB Tool",
            "tool_kind": "rag",
            "static_params": {"query": "SLA response time"},
            "rag_top_k": 2,
        },
    )

    execute = build_tool_node(node, runtime)
    result = await execute(
        {
            "input": {"prompt": "ignored input"},
            "last_output": "ignored last output",
            "context": {},
        }
    )

    assert retriever.calls == [("SLA response time", 2, [])]
    assert result["last_output"] == "No matching documents found in authorized collections."
    assert result["step_metrics"][0]["rag_chunks_retrieved"] == 0
