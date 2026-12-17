# Visual Studio Layout Redesign, Standardized AI Copilot & Workflow Lifecycle UX

## Intent & Why
- Move node creation (`Supervisor`, `Agent`, `Tool`, `Router`, `Human Gate`, plus `Start`/`End`) from the top toolbar to a dedicated left drag-and-drop `NodePalette` so users can drag nodes directly onto any canvas position or click to add them.
- Collapse the top two-row toolbar into a single row (placing `Live Input` inline on the left) to reclaim vertical space and shift the React Flow canvas upward.
- Move the AI Copilot from the left sidebar to a collapsible, resizable bottom panel under the center canvas, and standardize its input UX (`Enter` sends, `Shift+Enter` inserts a new line, auto-growing textarea, auto-scroll, thinking indicator).
- Keep the right `NodeInspector` panel completely untouched.
- Improve workflow lifecycle UX with dirty-state tracking, `Save` / `Save as Copy`, `Ctrl/Cmd+S`, and explicit `+ New` blank workflow creation from TopNav, Dashboard, and `/studio/new`.

## Approaches Considered
- **Selected:** Native HTML5 Drag & Drop with React Flow v12 `useReactFlow().screenToFlowPosition` + 3-column Studio flex layout (zero new dependencies, exact zoom/pan coordinate mapping, strictly within `AGENTS.md` locked stack).
- **Rejected:** Adding external DnD libraries (`dnd-kit`) or keeping a global sidebar copilot (adds unnecessary bundle weight or reduces canvas width).

## Constraints
- Locked stack: Next.js 15, TypeScript (`strict`, `noUncheckedIndexedAccess`), Tailwind CSS, `@xyflow/react` `^12.4.0`, Zustand `^5.0.0`, Zod `^3.24.0`, `lucide-react`. No new npm packages.
- `frontend/src/schemas/workflow.ts` and `frontend/src/components/panels/NodeInspector.tsx` remain untouched.
- No backend or database changes.
