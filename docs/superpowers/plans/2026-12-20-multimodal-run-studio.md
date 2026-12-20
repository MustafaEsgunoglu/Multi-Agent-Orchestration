# Multimodal Input/Output & Resizable Run Studio Panel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** Enable workflows to accept PDF/text/image inputs, run vision LLM calls, generate/edit images as artifacts via LiteLLM, and provide a resizable/fullscreen two-column Run & Output Studio panel.

**Architecture:** Reuse `PyMuPDF` for stateless document parsing, extend `WorkflowState` with `attachments` and `artifacts` while keeping text-only runs backward compatible, add `tool_kind: "image"` using Spec 1's encrypted `auth_api_key_id`, and replace the cramped top-bar input/output UI with a resizable `RunStudioPanel`.

**Tech Stack:** FastAPI, PyMuPDF (`fitz`), LangGraph, LiteLLM Python SDK, Next.js 15, TypeScript (Strict), Zod, Tailwind CSS.

**Spec:** `docs/superpowers/specs/2026-12-20-multimodal-run-studio-design.md`

## Global Constraints
1. Low-RAM: no S3/MinIO, no local ML/OCR models. Use `PyMuPDF` and in-process `LiteLLM`.
2. Zero plaintext secrets: image tool BYOK keys use `auth_api_key_id` only.
3. Single source of truth: `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts` stay 1-to-1 mirrored.
4. Backward compatible: text-only runs remain unchanged and omit `artifacts` when empty.
5. Windows PowerShell 5.1: use `;` instead of `&&`. Pytest binary: `backend\.venv\Scripts\pytest.exe`.

## Review Focus
- Unsupported file types return HTTP 400; oversized images (>5 MB) and docs (>10 MB) return HTTP 413.
- `AgentNode` must NOT flatten `list` multimodal message content with `str(...)`.
- Image `edit` must raise `ValueError` cleanly when no input image or prior image artifact exists.
- Text-only runs must keep `messages` content as plain `str` and omit `"artifacts"` from `EndNode` output.
- Resizable/fullscreen `RunStudioPanel` must not break flex layout (`min-h-0`) with `WorkflowCanvas` and `CopilotPanel`.

## Tasks
- **Task 1:** Backend attachment parsing endpoint (`POST /api/v1/executions/attachments/parse`) + `WorkflowState` / `compiler.py` / `nodes.py` multimodal & artifacts support + `backend/tests/test_multimodal_workflow.py`.
- **Task 2:** Image generation & editing tool (`tool_kind: "image"`) in `workflow.py`, `workflow.ts`, `uiConstants.ts`, `llm.py`, `tool_runtime.py` + `backend/tests/test_image_tool.py`.
- **Task 3:** Frontend `RunAttachment`/`RunArtifact`/`parseRunAttachment` in `api.ts` + resizable/fullscreen `RunStudioPanel.tsx`.
- **Task 4:** Wire `RunStudioPanel` into `WorkflowCanvas.tsx` (replacing top-bar input and `max-h-36` output) + add `IMAGE` tool configuration UI in `NodeInspector.tsx`.
