"""Tests for image generation and editing ToolNode support."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.engine.llm import ImageCallResult
from app.engine.tool_runtime import build_tool_executor
from app.schemas.workflow import NodePosition, ToolNode, ToolNodeData


@dataclass
class _Call:
    method: str
    kwargs: dict[str, Any]


class _FakeImageClient:
    def __init__(self, result: ImageCallResult | None = None) -> None:
        self.calls: list[_Call] = []
        self._result = result or ImageCallResult(
            data_url="data:image/png;base64,ZmFrZS1vdXRwdXQ=",
            content_type="image/png",
            model="gpt-image-1",
            revised_prompt=None,
        )

    async def aimage_generate(
        self,
        *,
        model: str,
        prompt: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult:
        self.calls.append(
            _Call(
                method="generate",
                kwargs={
                    "model": model,
                    "prompt": prompt,
                    "api_key": api_key,
                    "size": size,
                },
            )
        )
        return self._result

    async def aimage_edit(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        filename: str,
        content_type: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult:
        self.calls.append(
            _Call(
                method="edit",
                kwargs={
                    "model": model,
                    "prompt": prompt,
                    "image_bytes": image_bytes,
                    "filename": filename,
                    "content_type": content_type,
                    "api_key": api_key,
                    "size": size,
                },
            )
        )
        return self._result


def _make_image_node(
    *,
    node_id: str = "img_1",
    operation_name: str | None = "generate",
    static_params: dict[str, Any] | None = None,
    auth_api_key_id: UUID | None = None,
) -> ToolNode:
    return ToolNode(
        id=node_id,
        position=NodePosition(x=0, y=0),
        data=ToolNodeData(
            label="Image Tool",
            tool_kind="image",
            operation_name=operation_name,
            static_params=static_params or {},
            auth_api_key_id=auth_api_key_id,
        ),
    )


def test_tool_node_data_accepts_image_kind() -> None:
    data = ToolNodeData(label="Image Generator", tool_kind="image")
    assert data.tool_kind == "image"


@pytest.mark.asyncio
async def test_image_generate_calls_client_with_byok_key_and_returns_artifact() -> None:
    key_id = uuid4()
    fake_client = _FakeImageClient(
        ImageCallResult(
            data_url="data:image/png;base64,Z2VuZXJhdGVk",
            content_type="image/png",
            model="gpt-image-1",
        )
    )

    async def resolver(api_key_id: UUID) -> str | None:
        assert api_key_id == key_id
        return "sk-decrypted-byok"

    executor = build_tool_executor(
        db=None,
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        api_key_resolver=resolver,
        image_client=fake_client,
    )
    node = _make_image_node(
        node_id="img_gen",
        operation_name="generate",
        static_params={
            "prompt": "A minimalist blue icon for {{input.topic}}",
            "model": "gpt-image-1",
            "size": "512x512",
        },
        auth_api_key_id=key_id,
    )
    state: dict[str, Any] = {
        "input": {"topic": "cloud sync"},
        "last_output": "",
        "context": {},
        "attachments": [],
        "artifacts": [],
    }

    result = await executor(node, state)  # type: ignore[arg-type]

    assert len(fake_client.calls) == 1
    call = fake_client.calls[0]
    assert call.method == "generate"
    assert call.kwargs == {
        "model": "gpt-image-1",
        "prompt": "A minimalist blue icon for cloud sync",
        "api_key": "sk-decrypted-byok",
        "size": "512x512",
    }

    assert result["tool_kind"] == "image"
    assert result["operation"] == "generate"
    assert result["model"] == "gpt-image-1"
    assert result["output"] == "Generated image (img_gen_generate.png) using gpt-image-1."
    assert len(result["artifacts"]) == 1
    artifact = result["artifacts"][0]
    assert artifact["kind"] == "image"
    assert artifact["filename"] == "img_gen_generate.png"
    assert artifact["content_type"] == "image/png"
    assert artifact["data_url"] == "data:image/png;base64,Z2VuZXJhdGVk"
    assert artifact["model"] == "gpt-image-1"
    assert artifact["prompt"] == "A minimalist blue icon for cloud sync"
    assert artifact["id"]


@pytest.mark.asyncio
async def test_image_edit_uses_attached_input_image_bytes() -> None:
    raw_bytes = b"fake-input-png-bytes"
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    fake_client = _FakeImageClient()
    executor = build_tool_executor(
        db=None,
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        image_client=fake_client,
    )
    node = _make_image_node(
        node_id="img_edit",
        operation_name="edit",
        static_params={"prompt": "Make the sky sunset orange"},
    )
    state: dict[str, Any] = {
        "input": {},
        "last_output": "",
        "context": {},
        "attachments": [
            {
                "kind": "image",
                "filename": "photo.jpeg",
                "content_type": "image/jpeg",
                "data_url": f"data:image/jpeg;base64,{b64}",
            }
        ],
        "artifacts": [],
    }

    result = await executor(node, state)  # type: ignore[arg-type]

    assert len(fake_client.calls) == 1
    call = fake_client.calls[0]
    assert call.method == "edit"
    assert call.kwargs["image_bytes"] == raw_bytes
    assert call.kwargs["filename"] == "photo.jpeg"
    assert call.kwargs["content_type"] == "image/jpeg"
    assert call.kwargs["prompt"] == "Make the sky sunset orange"
    assert call.kwargs["model"] == "gpt-image-1"
    assert call.kwargs["size"] == "1024x1024"
    assert call.kwargs["api_key"] is None

    assert result["tool_kind"] == "image"
    assert result["operation"] == "edit"
    assert result["artifacts"][0]["filename"] == "img_edit_edit.png"
    assert result["artifacts"][0]["kind"] == "image"


@pytest.mark.asyncio
async def test_image_edit_prefers_latest_prior_artifact_over_attachment() -> None:
    attachment_bytes = b"from-attachment"
    old_artifact_bytes = b"old-artifact"
    latest_artifact_bytes = b"latest-artifact"
    fake_client = _FakeImageClient()
    executor = build_tool_executor(
        db=None,
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        image_client=fake_client,
    )
    node = _make_image_node(
        node_id="img_edit_2",
        operation_name="edit",
        static_params={"prompt": "Add subtle lighting"},
    )
    state: dict[str, Any] = {
        "input": {},
        "last_output": "",
        "context": {},
        "attachments": [
            {
                "kind": "image",
                "filename": "input.png",
                "data_url": f"data:image/png;base64,{base64.b64encode(attachment_bytes).decode('ascii')}",
            }
        ],
        "artifacts": [
            {
                "kind": "image",
                "filename": "step1.png",
                "data_url": f"data:image/png;base64,{base64.b64encode(old_artifact_bytes).decode('ascii')}",
            },
            {
                "kind": "image",
                "filename": "step2.webp",
                "data_url": f"data:image/webp;base64,{base64.b64encode(latest_artifact_bytes).decode('ascii')}",
            },
        ],
    }

    await executor(node, state)  # type: ignore[arg-type]

    assert len(fake_client.calls) == 1
    call = fake_client.calls[0]
    assert call.method == "edit"
    assert call.kwargs["image_bytes"] == latest_artifact_bytes
    assert call.kwargs["filename"] == "step2.webp"
    assert call.kwargs["content_type"] == "image/webp"


@pytest.mark.asyncio
async def test_image_edit_raises_when_no_source_image_exists() -> None:
    fake_client = _FakeImageClient()
    executor = build_tool_executor(
        db=None,
        tenant_id=uuid4(),
        workspace_id=uuid4(),
        image_client=fake_client,
    )
    node = _make_image_node(
        node_id="img_edit_fail",
        operation_name="edit",
        static_params={"prompt": "Add clouds"},
    )
    state: dict[str, Any] = {
        "input": {},
        "last_output": "",
        "context": {},
        "attachments": [],
        "artifacts": [],
    }

    with pytest.raises(
        ValueError,
        match="Image edit requires an attached or previously generated image.",
    ):
        await executor(node, state)  # type: ignore[arg-type]
    assert fake_client.calls == []
