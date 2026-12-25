"""TDD tests for attachment parsing endpoint and multimodal LangGraph workflow state/nodes."""

from __future__ import annotations

import base64
from typing import Any
from uuid import uuid4

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.core.tenant import TenantContext, get_current_tenant_context
from app.engine.compiler import compile_workflow
from app.engine.llm import LLMCallResult
from app.engine.nodes import ExecutionRuntime
from app.main import create_app


def _authed_client() -> TestClient:
    app = create_app()
    ctx = TenantContext(user_id=uuid4(), tenant_id=uuid4(), workspace_id=uuid4(), role="owner")
    app.dependency_overrides[get_current_tenant_context] = lambda: ctx
    return TestClient(app)


class RecordingLLMClient:
    """Mock LLMClient that captures exact messages passed to acomplete."""

    def __init__(self, responses: list[str]) -> None:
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
                "messages": messages,
                "api_key": api_key,
            }
        )
        text = self._responses.pop(0) if self._responses else "ok"
        return LLMCallResult(
            content=text,
            model=f"{provider}/{model}",
            prompt_tokens=20,
            completion_tokens=10,
            total_tokens=30,
            estimated_cost_usd=0.0005,
        )


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def test_parse_attachment_png_image() -> None:
    client = _authed_client()

    # Minimal 1x1 PNG header bytes
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    b64 = base64.b64encode(png_bytes).decode("ascii")

    res = client.post(
        "/api/v1/executions/attachments/parse",
        json={
            "filename": "sample.png",
            "content_type": "image/png",
            "content_base64": f"data:image/png;base64,{b64}",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "image"
    assert body["filename"] == "sample.png"
    assert body["content_type"] == "image/png"
    assert body["size_bytes"] == len(png_bytes)
    assert body["data_url"] == f"data:image/png;base64,{b64}"
    assert body["id"]
    assert body["truncated"] is False


def test_parse_attachment_pdf_document() -> None:
    client = _authed_client()

    pdf_bytes = _make_pdf_bytes("Quarterly revenue increased by 24 percent.")
    b64 = base64.b64encode(pdf_bytes).decode("ascii")

    res = client.post(
        "/api/v1/executions/attachments/parse",
        json={
            "filename": "q4_report.pdf",
            "content_type": "application/pdf",
            "content_base64": b64,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "document"
    assert body["filename"] == "q4_report.pdf"
    assert body["content_type"] == "application/pdf"
    assert body["page_count"] == 1
    assert "Quarterly revenue increased by 24 percent." in (body["extracted_text"] or "")
    assert body["size_bytes"] == len(pdf_bytes)
    assert body["truncated"] is False


def test_parse_attachment_txt_file() -> None:
    client = _authed_client()

    raw = b"Hello multimodal world!\nLine two."
    b64 = base64.b64encode(raw).decode("ascii")

    res = client.post(
        "/api/v1/executions/attachments/parse",
        json={
            "filename": "notes.txt",
            "content_type": "text/plain",
            "content_base64": b64,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "document"
    assert body["page_count"] == 1
    assert body["extracted_text"] == "Hello multimodal world!\nLine two."
    assert body["truncated"] is False


def test_parse_attachment_rejects_unsupported_extension() -> None:
    client = _authed_client()

    b64 = base64.b64encode(b"MZfakeexe").decode("ascii")
    res = client.post(
        "/api/v1/executions/attachments/parse",
        json={
            "filename": "malware.exe",
            "content_type": "application/octet-stream",
            "content_base64": b64,
        },
    )
    assert res.status_code == 400


def test_parse_attachment_rejects_oversized_image() -> None:
    client = _authed_client()

    oversized = b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024)
    b64 = base64.b64encode(oversized).decode("ascii")
    res = client.post(
        "/api/v1/executions/attachments/parse",
        json={
            "filename": "huge.png",
            "content_type": "image/png",
            "content_base64": b64,
        },
    )
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_multimodal_start_and_agent_preserve_image_blocks_and_inject_document_text() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "analyst",
                "type": "agent",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Analyst", "provider": "openai", "model": "gpt-4o-mini"},
            },
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "analyst"},
            {"id": "e2", "source": "analyst", "target": "end"},
        ],
    }

    fake_llm = RecordingLLMClient(["Analysis complete."])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=fake_llm,
    )
    compiled = compile_workflow(definition, runtime)

    data_url = "data:image/png;base64,iVBORw0KGgo="
    result = await compiled.ainvoke(
        {
            "prompt": "Compare the chart with the report.",
            "attachments": [
                {
                    "id": "img-1",
                    "kind": "image",
                    "filename": "chart.png",
                    "content_type": "image/png",
                    "size_bytes": 123,
                    "data_url": data_url,
                },
                {
                    "id": "doc-1",
                    "kind": "document",
                    "filename": "summary.pdf",
                    "content_type": "application/pdf",
                    "size_bytes": 456,
                    "page_count": 2,
                    "extracted_text": "Revenue grew 18% YoY.",
                },
            ],
        },
        thread_id="t-multimodal-1",
    )

    assert result.status == "completed"
    assert len(fake_llm.calls) == 1
    sent_messages = fake_llm.calls[0]["messages"]
    user_msg = next(m for m in sent_messages if m["role"] == "user")
    assert isinstance(user_msg["content"], list)
    assert user_msg["content"][0]["type"] == "text"
    assert "Compare the chart with the report." in user_msg["content"][0]["text"]
    assert "[Attached Document: summary.pdf (2 page(s))]\nRevenue grew 18% YoY." in user_msg["content"][0]["text"]
    assert user_msg["content"][1] == {"type": "image_url", "image_url": {"url": data_url}}


@pytest.mark.asyncio
async def test_tool_artifacts_propagate_to_end_node_output() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "render",
                "type": "tool",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Render", "tool_kind": "http", "operation_name": "make_chart"},
            },
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "render"},
            {"id": "e2", "source": "render", "target": "end"},
        ],
    }

    expected_artifact = {
        "kind": "image",
        "title": "Sales Chart",
        "url": "https://example.com/chart.png",
    }

    async def fake_tool_executor(_node: Any, _state: Any) -> dict[str, Any]:
        return {"output": "Chart generated.", "artifacts": [expected_artifact]}

    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        tool_executor=fake_tool_executor,
    )
    compiled = compile_workflow(definition, runtime)
    result = await compiled.ainvoke({"prompt": "Generate chart"}, thread_id="t-artifacts-1")

    assert result.status == "completed"
    assert result.output == {"result": "Chart generated.", "artifacts": [expected_artifact]}


@pytest.mark.asyncio
async def test_text_only_workflow_keeps_plain_string_and_omits_artifacts() -> None:
    definition = {
        "schema_version": "1.0",
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 0, "y": 0}, "data": {"label": "Start"}},
            {
                "id": "writer",
                "type": "agent",
                "position": {"x": 200, "y": 0},
                "data": {"label": "Writer", "provider": "openai", "model": "gpt-4o-mini"},
            },
            {"id": "end", "type": "end", "position": {"x": 400, "y": 0}, "data": {"label": "End"}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "writer"},
            {"id": "e2", "source": "writer", "target": "end"},
        ],
    }

    fake_llm = RecordingLLMClient(["Plain text response."])
    runtime = ExecutionRuntime(
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        llm_client=fake_llm,
    )
    compiled = compile_workflow(definition, runtime)
    result = await compiled.ainvoke({"prompt": "Just text please"}, thread_id="t-text-only-1")

    assert result.status == "completed"
    assert result.output == {"result": "Plain text response."}
    assert "artifacts" not in result.output

    sent_messages = fake_llm.calls[0]["messages"]
    user_msg = next(m for m in sent_messages if m["role"] == "user")
    assert isinstance(user_msg["content"], str)
    assert user_msg["content"] == "Just text please"
