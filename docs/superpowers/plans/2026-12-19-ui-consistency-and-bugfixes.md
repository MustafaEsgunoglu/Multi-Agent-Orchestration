# UI Inconsistencies & Bug Fixes Plan (Superpowers Subagent-Driven Development)

> **Execution:** Subagent-driven development (`subagent-driven-development`). Implementers use `Gemini Helium (Medium)`; reviewers use `Gemini Neon (Medium)`.

## Global Constraints
- Frontend stack: Next.js 15 (App Router), React 19, TypeScript (strict), Tailwind CSS, Zustand, Zod, Lucide icons.
- Shell is Windows PowerShell 5.1 (use `;`, never `&&`).
- All UI copy must be consistently in English (dark slate theme: `slate-950`/`slate-900`/`slate-800` surfaces, `sky-600`/`emerald-600`/`rose-600` accents).
- Do NOT modify backend files or `frontend/src/schemas/workflow.ts` (keep canonical schema intact).

---

## Tasks

### Task 1: Shared UI Constants, Reusable `ConfirmModal`, and Store Reset Actions
**Files to create:**
- `frontend/src/lib/uiConstants.ts`:
  - Export `PROVIDER_MODELS: Record<string, { id: string; label: string }[]>` (deepseek, openai, anthropic, google, groq, mistral, openrouter — exact entries currently in `NodeInspector.tsx`).
  - Export `PROVIDER_LABELS: Record<string, string>` (DeepSeek, OpenAI, Anthropic, Google Gemini, Groq, Mistral, OpenRouter, custom: `"Custom"`).
  - Export `TOOL_KINDS = ["mcp", "openapi", "rag", "http"] as const`.
  - Export `CollectionColor = "sky" | "emerald" | "amber" | "violet" | "rose" | "slate"`, `COLLECTION_COLORS` array (exact color metadata currently in `knowledge/page.tsx`: `id`, `label`, `dot`, `swatch`, `badge`, `activePill`), and `getCollectionColorMeta(color: string | null | undefined)` defaulting to the `"sky"` entry.
- `frontend/src/components/ui/ConfirmModal.tsx`:
  - `"use client"` reusable accessible dark confirmation modal matching `TopNav.tsx` / `PoolNodeModal.tsx` styling.
  - Props: `open: boolean`, `title: string`, `description: React.ReactNode`, `confirmLabel?: string` (default `"Confirm"`), `cancelLabel?: string` (default `"Cancel"`), `variant?: "danger" | "warning"` (default `"danger"`), `busy?: boolean`, `error?: string | null`, `onConfirm: () => void`, `onCancel: () => void`.
  - Features: `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, `Escape` key closes when `!busy`, backdrop click closes when `!busy`, `AlertTriangle` icon badge styled in rose (`danger`) or amber (`warning`), optional error box, disabled buttons when `busy`.

**Files to edit:**
- `frontend/src/stores/nodePoolStore.ts`: add `reset: () => void` to `NodePoolStoreState` that sets `{ items: [], loading: false, error: null }`.
- `frontend/src/stores/knowledgeStore.ts`: add `reset: () => void` to `KnowledgeStoreState` that sets `{ collections: [], documents: [], loadingCollections: false, loadingDocuments: false, error: null }`.

**Verify:** `Set-Location "frontend"; npm run typecheck` exits 0.

---

### Task 2: Fix TopNav, Auth Page, and Dashboard UI Bugs & Inconsistencies
**Files to edit:**
- `frontend/src/components/layout/TopNav.tsx`:
  1. Replace the inline Turkish delete modal (`"Workflow'u Sil"`, `"Hayır"`, `"Evet, Sil"`, `"Siliniyor..."`) with `<ConfirmModal>` using English copy (`title="Delete Workflow"`, description referencing `workflowName || "Untitled Workflow"` and `"This action cannot be undone."`, `confirmLabel={deleting ? "Deleting..." : "Delete"}`, `cancelLabel="Cancel"`, `variant="danger"`, `busy={deleting}`, `error={deleteError}`). Remove now-unused `AlertTriangle` import and custom Escape listener if fully handled by `ConfirmModal`.
  2. Replace `window.confirm("You have unsaved changes. Start a new blank workflow anyway?")` in `handleNewWorkflow` with a second `<ConfirmModal>` state (`newWorkflowConfirmOpen`, `variant="warning"`, `title="Unsaved Changes"`, `confirmLabel="Start Blank Workflow"`, `cancelLabel="Cancel"`).
  3. In `handleSignOut`, also call `useNodePoolStore.getState().reset()` and `useKnowledgeStore.getState().reset()` so stale workspace data is cleared across pages.
  4. Change `"+ New Blank Workflow"` to `"New Blank Workflow"` (already has `<FilePlus2>` icon).
  5. Add `aria-label="Sign out"` to the sign-out button.
  6. Header responsiveness: add `gap-4` on `<header>`, `min-w-0` on the left flex container, `shrink-0 whitespace-nowrap` on `<nav>`, and on the brand text `<span>` use `isStudio ? "hidden text-sm text-slate-100 xl:inline" : "text-sm text-slate-100"` so the studio top bar never overflows on medium viewports.
- `frontend/src/app/auth/page.tsx`:
  1. Clear `error` (`setError(null)`) when clicking either `"Create Tenant Account"` (`register`) or `"Sign In"` (`login`) mode tabs.
- `frontend/src/app/page.tsx`:
  1. Replace instant unconfirmed `handleDelete` with `<ConfirmModal>`: track `deleteTarget: WorkflowRecord | null`, `deleting: boolean`, `deleteError: string | null`. Clicking the trash icon calls `e.preventDefault(); e.stopPropagation(); setDeleteError(null); setDeleteTarget(wf);`. Confirming calls `deleteWorkflowRecord(deleteTarget.id)` inside `try/catch/finally`, refreshes workflows, and closes modal (or displays `deleteError`). Add `aria-label={`Delete ${wf.name}`}` to the trash button.
  2. Derive `TEMPLATES` node counts from `WORKFLOW_TEMPLATES` in `@/stores/workflowStore` (instead of hardcoded `nodes: 6` / `nodes: 4`).
  3. Change `"+ New Workflow"` button label to `"New Workflow"` (already has `<FilePlus2>` icon).

**Verify:** `Set-Location "frontend"; npm run typecheck` exits 0.

---

### Task 3: Fix NodeInspector, PoolNodeModal, NodePalette & WorkflowNodeCard Bugs
**Files to edit:**
- `frontend/src/components/panels/NodeInspector.tsx`:
  1. Import `PROVIDER_MODELS`, `PROVIDER_LABELS`, `TOOL_KINDS`, `getCollectionColorMeta` from `@/lib/uiConstants` (and remove local `PROVIDER_MODELS` declaration).
  2. Fix `isCustomModel` bug: change `presetModels.length > 0 && !presetModels.some((m) => m.id === currentModel)` to `presetModels.length === 0 || !presetModels.some((m) => m.id === currentModel)` so `provider: "custom"` properly shows the custom model input.
  3. Render `Provider` `<select>` options from `Object.keys(PROVIDER_MODELS)` using `PROVIDER_LABELS` (and include `"custom"` as an option).
  4. **Fix broken Tool node inspector**: whenever `selected.type === "tool"`, render `Tool Kind` (`<select>` over `TOOL_KINDS`, updating `tool_kind`) and `Operation Name` (`<input>` updating `operation_name: e.target.value.trim() ? e.target.value : null`), respecting `disabled={isLinked}` and `lockedInputClass`. Keep the `selected.data.tool_kind === "rag"` RAG settings card directly below it so users can switch any Tool node to `rag` and configure `rag_top_k` + Authorized Collections.
  5. Clamp `rag_top_k` safely on change (`Math.max(1, Math.min(20, Number.isNaN(val) ? 5 : Math.round(val)))`) in both the Agent RAG and Tool RAG inputs.
  6. Replace the 6-way inline `col.color === ...` ternary in `renderAuthorizedCollectionsSection` with `getCollectionColorMeta(col.color).dot`.
- `frontend/src/components/panels/PoolNodeModal.tsx`:
  1. Import `PROVIDER_MODELS`, `PROVIDER_LABELS`, `TOOL_KINDS`, `getCollectionColorMeta` from `@/lib/uiConstants`; remove local `PROVIDER_LABELS`, `TOOL_KINDS`, and the `PROVIDER_MODELS` import from `NodeInspector`.
  2. Replace the 6-way inline `col.color === ...` ternary in `renderAuthorizedCollections` with `getCollectionColorMeta(col.color).dot`.
- `frontend/src/components/canvas/WorkflowNodeCard.tsx`:
  1. Change provider fallback from `String(typedData.provider || "openai")` to `String(typedData.provider || "deepseek")`.
  2. Show the `pgvector RAG` badge when `Boolean(typedData.rag_enabled) || (nodeType === "tool" && typedData.tool_kind === "rag")`.
- `frontend/src/components/canvas/NodePalette.tsx`:
  1. Only render the `{items.length}` pill on the `Node Pool` tab when `hasToken` is true.
  2. In the signed-out Node Pool state card, add a `<Link href="/auth">` `"Sign In"` button styled consistently with `knowledge/page.tsx`.

**Verify:** `Set-Location "frontend"; npm run typecheck` exits 0.

---

### Task 4: Fix WorkflowCanvas & HumanApprovalModal UX, Copy & Accessibility
**Files to edit:**
- `frontend/src/components/canvas/WorkflowCanvas.tsx`:
  1. Import `X` from `lucide-react`.
  2. Change default `livePrompt` from `"Merhaba, bu akışı kısaca test et."` to `"Hello, please run a quick test of this workflow."`.
  3. Remove hardcoded `"DeepSeek"` from UI strings:
     - `"Run Live (DeepSeek)"` -> `"Run Live"`
     - `"Live Output (DeepSeek)"` -> `"Live Output"`
     - `"Executing saved workflow via DeepSeek & recording to Supabase..."` -> `"Executing saved workflow & recording run..."`
     - `"Running live LangGraph workflow via DeepSeek..."` -> `"Running live LangGraph workflow..."`
  4. Add `handleResetRun()` that calls `resetRunOverlay()`, `setLiveOutput(null)`, and `setToast(null)`, and wire the `RotateCcw` button to `handleResetRun` with `aria-label="Reset live status"`.
  5. Add a dismiss (`<X className="h-3.5 w-3.5" />`) button with `aria-label="Dismiss notification"` to the `toast` banner (flex justify-between items-center).
  6. Add a close (`<X className="h-3.5 w-3.5" />`) button with `aria-label="Close live output"` to the `liveOutput` header bar.
- `frontend/src/components/panels/HumanApprovalModal.tsx`:
  1. Add `Escape` keydown listener (closes when `!submitting`) and backdrop click-to-close (`onClick={() => { if (!submitting) onClose(); }}` + `onClick={(e) => e.stopPropagation()}` on the dialog card).
  2. Add `role="dialog"`, `aria-modal="true"`, `aria-labelledby="human-approval-title"` on the dialog card, `id="human-approval-title"` on the `<h3>`, and `aria-label="Close modal"` + `disabled={submitting}` on the close button.

**Verify:** `Set-Location "frontend"; npm run typecheck` exits 0.

---

### Task 5: Fix Knowledge Base & Execution Runs Pages Layout, Counts, Status Badges & Modals
**Files to edit:**
- `frontend/src/app/knowledge/page.tsx`:
  1. Import `COLLECTION_COLORS`, `type CollectionColor`, `getCollectionColorMeta` from `@/lib/uiConstants` and `ConfirmModal` from `@/components/ui/ConfirmModal`; remove local `COLLECTION_COLORS`, `DEFAULT_COLOR_META`, `getColorMeta`, and `CollectionColor`.
  2. Add `w-full` to all three top-level container `<div>`s (`mx-auto w-full max-w-7xl ...`) so flex-col `<main>` never shrinks them.
  3. Replace nested `<main className="space-y-6 lg:col-span-9">` with `<div className="space-y-6 lg:col-span-9">` (avoiding invalid nested `<main>` inside `layout.tsx`'s `<main>`).
  4. Fix the "All Documents" badge count bug: track `allDocsCount: number | null` state; whenever `filter.type === "all"` finishes loading documents (or `documents` changes while `filter.type === "all"`), set `allDocsCount(documents.length)`. Also increment/decrement `allDocsCount` on successful upload/delete when not in `"all"` view. Display `allDocsCount ?? totalDocsCount` on the "All Documents" button so switching to "Uncategorized" or a collection never causes the total count to drop.
  5. Make collection edit/delete action buttons accessible to keyboard users: add `focus:opacity-100 group-focus-within:opacity-100` and `aria-label={`Edit ${col.name}`}` / `aria-label={`Delete ${col.name}`}`.
  6. Replace `window.confirm(...)` in `handleDeleteCollection` and `handleDeleteDocument` with `<ConfirmModal>` state (`pendingDelete: { kind: "collection"; col: KnowledgeCollectionRecord } | { kind: "document"; id: string; filename: string } | null`).
  7. Change `"+ New Collection"` button text to `"New Collection"` (already has `<FolderPlus>` icon).
- `frontend/src/app/runs/page.tsx`:
  1. Add `getStoredToken()` auth check (`authChecked`, `isAuthenticated`) matching `knowledge/page.tsx`: when unauthenticated, render a clean centered Sign In card with `<Link href="/auth">` instead of firing an unauthorized API request.
  2. Add a `getRunStatusBadgeClass(status: string)` helper color-coding statuses consistently:
     - `completed`: `border-emerald-500/30 bg-emerald-500/15 text-emerald-300`
     - `failed`: `border-rose-500/30 bg-rose-500/15 text-rose-300`
     - `waiting_for_approval`: `border-fuchsia-500/30 bg-fuchsia-500/15 text-fuchsia-300`
     - `running`: `border-sky-500/30 bg-sky-500/15 text-sky-300`
     - default: `border-slate-700 bg-slate-800 text-slate-300`
  3. Wrap `<table>` in `<div className="overflow-x-auto">`.
  4. Disable the Refresh button while `loading` and spin `<RefreshCw>` when `loading` is true.

**Verify:** `Set-Location "frontend"; npm run typecheck; npm run build` both exit 0.
