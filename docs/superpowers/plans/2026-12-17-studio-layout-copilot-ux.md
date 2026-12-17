# Visual Studio Layout Redesign, Standardized AI Copilot & Workflow Lifecycle UX

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the Visual Studio layout with a left drag-and-drop Node Palette, single-row top bar, collapsible/resizable bottom AI Copilot with standard chatbot input UX, and cleaner Save / New Workflow lifecycle controls while keeping `NodeInspector` untouched.

**Architecture:** Extract shared node metadata into `nodeMeta.ts`, enhance `workflowStore.ts` with `BLANK_WORKFLOW`, dirty tracking, and position-aware `addNode`, build `NodePalette.tsx` and `CopilotPanel.tsx`, wire HTML5 DnD + `screenToFlowPosition` + Save/Save-as-Copy into `WorkflowCanvas.tsx`, and assemble the 3-column layout with `+ New` workflow creation in `studio/[workflowId]/page.tsx`, `TopNav.tsx`, and `page.tsx`.

**Tech Stack:** Next.js 15, TypeScript (strict), Tailwind CSS, `@xyflow/react` v12, Zustand v5, Zod, `lucide-react`.

**Spec:** `docs/superpowers/specs/2026-12-17-studio-layout-copilot-ux-design.md`

## Global Constraints
- Strictly locked frontend stack (`AGENTS.md`): Next.js 15, TypeScript (`strict: true`, `noUncheckedIndexedAccess: true`), Tailwind CSS, `@xyflow/react` (`^12.4.0`), Zustand (`^5.0.0`), Zod (`^3.24.0`), `lucide-react`. Do NOT install any new npm packages.
- `frontend/src/schemas/workflow.ts` (`WorkflowDefinition`) MUST remain unchanged.
- `frontend/src/components/panels/NodeInspector.tsx` MUST remain completely untouched.
- No backend or database changes.

---

### Task 1: Shared Node Metadata & Workflow Store Enhancements
**Files:**
- Create: `frontend/src/components/canvas/nodeMeta.ts`
- Modify: `frontend/src/components/canvas/WorkflowNodeCard.tsx`
- Modify: `frontend/src/stores/workflowStore.ts`

- [ ] Implement `nodeMeta.ts` (`DND_NODE_MIME`, `NodeMetaItem`, `NODE_META`, `PALETTE_AGENT_TYPES`, `PALETTE_FLOW_TYPES`, `isWorkflowNodeType`).
- [ ] Update `WorkflowNodeCard.tsx` to import `NODE_META` from `nodeMeta.ts`.
- [ ] Update `workflowStore.ts` with `BLANK_WORKFLOW`, `isDirty`, `lastSavedAt`, `createNewWorkflow`, `markSaved`, position-aware `addNode`, and accurate dirty tracking.
- [ ] Verify `cd frontend; npm run typecheck` passes and commit.

### Task 2: Left Drag-and-Drop Node Palette
**Files:**
- Create: `frontend/src/components/canvas/NodePalette.tsx`

- [ ] Implement `NodePalette` (`w-56`, `"NODE PALETTE"`, `"Agents & Logic"` and `"Flow Control"` groups, HTML5 draggable + click-to-add buttons).
- [ ] Verify `cd frontend; npm run typecheck` passes and commit.

### Task 3: Bottom Collapsible & Resizable AI Copilot Panel with Standard Chatbot UX
**Files:**
- Create: `frontend/src/components/copilot/CopilotPanel.tsx`

- [ ] Implement `CopilotPanel` with top drag-resize handle (150px–55vh, default 210px), collapse/expand header, auto-scrolling messages, loading indicator, and auto-growing `<textarea>` (`Enter` sends, `Shift+Enter` newline).
- [ ] Verify `cd frontend; npm run typecheck` passes and commit.

### Task 4: Streamlined Single-Row Canvas Top Bar, Drag-and-Drop Target & Cleaner Save UX
**Files:**
- Modify: `frontend/src/components/canvas/WorkflowCanvas.tsx`

- [ ] Wrap with `<ReactFlowProvider>`, merge `Live Input` into the single-row top bar, remove `Add Node:` buttons.
- [ ] Add `onDragOver`/`onDragLeave`/`onDrop` using `screenToFlowPosition`.
- [ ] Add dirty indicator on `Save`, `Save as Copy` (`CopyPlus`), `workflow:saved` event dispatch, and `Ctrl/Cmd+S` shortcut.
- [ ] Verify `cd frontend; npm run typecheck` passes and commit.

### Task 5: New Workflow Creation UX & 3-Column Studio Assembly
**Files:**
- Modify: `frontend/src/app/studio/[workflowId]/page.tsx`
- Modify: `frontend/src/components/layout/TopNav.tsx`
- Modify: `frontend/src/app/page.tsx`
- Delete: `frontend/src/components/copilot/CopilotSidebar.tsx`

- [ ] Assemble 3-column layout in `studio/[workflowId]/page.tsx` and handle `wfId === "new"`.
- [ ] Add status dot, `+ New` button, `+ New Blank Workflow` dropdown item, unsaved confirmation, and `workflow:saved` listener in `TopNav.tsx`.
- [ ] Add `+ New Workflow` link in `page.tsx`.
- [ ] Verify zero remaining references to `CopilotSidebar`, delete `CopilotSidebar.tsx`, run `npm run typecheck` and `npm run build`, verify `NodeInspector.tsx` diff is empty, and commit.
