# Spec 2 Design: Multimodal Input/Output & Resizable Run Studio Panel

**Date:** 2026-12-20
**Status:** Approved

## Intent & Why
Workflows are currently limited to single-line text inputs and plain-text outputs inside a cramped `max-h-36` bar. This spec opens workflows to multimodal inputs (PDF, TXT, MD, CSV, JSON, PNG/JPEG/WebP images), vision-capable LLM calls, image generation/editing tools producing visual artifacts, and a resizable/expandable two-column Run & Output Studio panel.

## Goals
- Add stateless `POST /api/v1/executions/attachments/parse` using existing `PyMuPDF` (`parse_document_bytes`) for documents (≤ 10 MB, capped at 60k chars) and validated base64 `data_url` encoding for images (≤ 5 MB).
- Extend `WorkflowState` with `attachments` and `artifacts`, preserve multimodal content blocks in `StartNode` → `AgentNode`, and propagate `artifacts` from `ToolNode` → `EndNode` / SSE events.
- Add `tool_kind: "image"` (`generate` / `edit`) backed by in-process `LiteLLM` (`aimage_generation` / `aimage_edit`) and Spec 1's encrypted `auth_api_key_id`.
- Build a resizable (`180px–78vh`), collapsible, fullscreen-capable two-column `RunStudioPanel` with multi-line prompt, drag-and-drop file attachments, copy/download output, and artifact image preview/lightbox/download.

## Constraints
- **Low-RAM Constraint (`AGENTS.md` #2):** Zero extra storage services (no S3/MinIO) and zero local ML/OCR models.
- **Zero Plaintext Secrets (`AGENTS.md` #3):** Image tool BYOK keys reference `auth_api_key_id` only.
- **Single Source of Truth (`AGENTS.md` #5):** `backend/app/schemas/workflow.py` and `frontend/src/schemas/workflow.ts` stay mirrored 1-to-1.
- **Backward Compatibility:** Text-only runs (`{"prompt": "..."}` with no attachments/artifacts) keep identical behavior.
