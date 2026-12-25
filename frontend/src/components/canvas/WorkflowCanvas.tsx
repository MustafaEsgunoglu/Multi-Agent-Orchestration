"use client";

import "@xyflow/react/dist/style.css";

import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type NodeTypes,
} from "@xyflow/react";
import { CheckCircle2, CopyPlus, Play, RotateCcw, Save, TerminalSquare, X, Zap } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type DragEvent } from "react";

import {
  DND_NODE_MIME,
  DND_POOL_NODE_MIME,
  isPoolNodeType,
  isWorkflowNodeType,
} from "@/components/canvas/nodeMeta";
import { WorkflowNodeCard } from "@/components/canvas/WorkflowNodeCard";
import {
  HumanApprovalModal,
  PendingApprovalState,
} from "@/components/panels/HumanApprovalModal";
import { RunStudioPanel } from "@/components/panels/RunStudioPanel";
import {
  createWorkflow,
  executeWorkflowOnBackend,
  getStoredToken,
  type NodePoolRecord,
  type RunArtifact,
  type RunAttachment,
  resumeDevWorkflowRun,
  resumeExecutionRun,
  streamDevWorkflowRun,
  updateWorkflow,
  validateWorkflowOnBackend,
} from "@/lib/api";
import { useWorkflowStore } from "@/stores/workflowStore";

const nodeTypes: NodeTypes = {
  start: WorkflowNodeCard,
  end: WorkflowNodeCard,
  supervisor: WorkflowNodeCard,
  agent: WorkflowNodeCard,
  tool: WorkflowNodeCard,
  router: WorkflowNodeCard,
  human_approval: WorkflowNodeCard,
};

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function extractArtifacts(raw: unknown): RunArtifact[] {
  if (!Array.isArray(raw)) return [];
  const out: RunArtifact[] = [];
  for (const item of raw) {
    if (
      item &&
      typeof item === "object" &&
      typeof (item as Record<string, unknown>).id === "string" &&
      typeof (item as Record<string, unknown>).data_url === "string"
    ) {
      out.push(item as RunArtifact);
    }
  }
  return out;
}

function mergeArtifacts(existing: RunArtifact[], incoming: RunArtifact[]): RunArtifact[] {
  if (incoming.length === 0) return existing;
  const seen = new Set(existing.map((a) => a.id));
  const next = [...existing];
  for (const art of incoming) {
    if (!seen.has(art.id)) {
      seen.add(art.id);
      next.push(art);
    }
  }
  return next;
}

function WorkflowCanvasInner() {
  const router = useRouter();
  const { screenToFlowPosition } = useReactFlow();
  const {
    activeWorkflowId,
    workflowName,
    nodes,
    edges,
    onNodesChange,
    onEdgesChange,
    onConnect,
    selectNode,
    addNode,
    addPoolNode,
    exportDefinition,
    loadSavedWorkflow,
    markSaved,
    isDirty,
    setNodeStatus,
    resetRunOverlay,
    setRunSummary,
    totalTokens,
    totalCostUsd,
    isRunning,
  } = useWorkflowStore();

  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [pendingApproval, setPendingApproval] = useState<PendingApprovalState | null>(null);
  const [livePrompt, setLivePrompt] = useState("Hello, please run a quick test of this workflow.");
  const [liveOutput, setLiveOutput] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<RunAttachment[]>([]);
  const [liveArtifacts, setLiveArtifacts] = useState<RunArtifact[]>([]);
  const [runPanelExpanded, setRunPanelExpanded] = useState(true);
  const [isDragOver, setIsDragOver] = useState(false);

  const streamAbortRef = useRef<AbortController | null>(null);
  const simulationRunIdRef = useRef(0);
  const prevWorkflowIdRef = useRef<string | null>(null);

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort();
      streamAbortRef.current = null;
      simulationRunIdRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevWorkflowIdRef.current === null) {
      prevWorkflowIdRef.current = activeWorkflowId;
      return;
    }
    if (prevWorkflowIdRef.current !== activeWorkflowId) {
      prevWorkflowIdRef.current = activeWorkflowId;
      streamAbortRef.current?.abort();
      streamAbortRef.current = null;
      simulationRunIdRef.current += 1;
      setLiveOutput(null);
      setLiveArtifacts([]);
      setAttachments([]);
      setPendingApproval(null);
      setToast(null);
    }
  }, [activeWorkflowId]);

  function openApprovalModal(
    mode: "saved" | "dev",
    runOrThreadId: string,
    intr: Record<string, unknown>,
  ) {
    const allowedRaw = Array.isArray(intr.allowed_actions)
      ? (intr.allowed_actions as ("approve" | "reject" | "edit")[])
      : (["approve", "reject", "edit"] as ("approve" | "reject" | "edit")[]);
    setPendingApproval({
      mode,
      runOrThreadId,
      nodeId: String(intr.node_id || "human_approval"),
      label: String(intr.label || "Human Approval"),
      promptMessage: String(
        intr.prompt_message || "Review the agent output and approve or reject to continue.",
      ),
      lastOutput: String(intr.last_output || ""),
      allowedActions: allowedRaw,
    });
  }

  async function handleApprovalDecision(
    action: "approve" | "reject" | "edit",
    editedOutput?: string,
  ) {
    if (!pendingApproval) return;
    const prevApprovalNodeId = pendingApproval.nodeId;
    setResuming(true);
    try {
      if (pendingApproval.mode === "saved") {
        const resumed = await resumeExecutionRun(pendingApproval.runOrThreadId, {
          action,
          edited_output: editedOutput,
        });
        for (const step of resumed.steps ?? []) {
          setNodeStatus(
            step.node_id,
            step.status === "failed"
              ? "failed"
              : step.status === "waiting_approval"
                ? "waiting_approval"
                : "completed",
          );
        }
        if (resumed.status === "waiting_for_approval" && resumed.interrupt_payload) {
          if (action !== "reject") setNodeStatus(prevApprovalNodeId, "completed");
          const pausedId = String(resumed.interrupt_payload.node_id || "");
          if (pausedId) setNodeStatus(pausedId, "waiting_approval");
          setLiveOutput(String(resumed.interrupt_payload.last_output || ""));
          openApprovalModal("saved", resumed.id, resumed.interrupt_payload);
          setToast({
            kind: "ok",
            text: `Resumed (${action}); run #${resumed.id.slice(0, 8)} paused at Human Approval (${pausedId}).`,
          });
        } else if (resumed.status === "failed") {
          if (action === "reject") setNodeStatus(prevApprovalNodeId, "failed");
          const errMsg = String(resumed.output_payload?.error || "Workflow execution failed.");
          const out = resumed.output_payload?.result;
          if (out) setLiveOutput(String(out));
          setToast({
            kind: "err",
            text: `Run #${resumed.id.slice(0, 8)} failed: ${errMsg}`,
          });
          setPendingApproval(null);
        } else {
          if (action !== "reject") setNodeStatus(prevApprovalNodeId, "completed");
          const out = resumed.output_payload?.result;
          if (out) setLiveOutput(String(out));
          const savedArtifacts = extractArtifacts(resumed.output_payload?.artifacts);
          if (savedArtifacts.length > 0) setLiveArtifacts(savedArtifacts);
          setToast({
            kind: "ok",
            text: `Resumed (${action}) & completed run #${resumed.id.slice(0, 8)}!`,
          });
          setPendingApproval(null);
        }
        setRunSummary(resumed.total_tokens, Number(resumed.estimated_cost_usd), false);
      } else {
        const exported = exportDefinition();
        if (!exported.ok) {
          setToast({ kind: "err", text: exported.error });
          return;
        }
        const resumed = await resumeDevWorkflowRun({
          definition: exported.definition,
          thread_id: pendingApproval.runOrThreadId,
          action,
          edited_output: editedOutput,
        });
        for (const step of resumed.step_metrics ?? []) {
          setNodeStatus(
            step.node_id,
            step.status === "failed"
              ? "failed"
              : step.status === "waiting_approval"
                ? "waiting_approval"
                : "completed",
          );
        }
        if (resumed.status === "waiting_for_approval" && resumed.interrupt_payload) {
          if (action !== "reject") setNodeStatus(prevApprovalNodeId, "completed");
          const pausedId = String(resumed.interrupt_payload.node_id || "");
          if (pausedId) setNodeStatus(pausedId, "waiting_approval");
          setLiveOutput(String(resumed.interrupt_payload.last_output || ""));
          openApprovalModal("dev", resumed.thread_id, resumed.interrupt_payload);
          setToast({
            kind: "ok",
            text: `Resumed (${action}); paused at Human Approval (${pausedId}).`,
          });
        } else if (resumed.status === "failed") {
          if (action === "reject") setNodeStatus(prevApprovalNodeId, "failed");
          const errMsg = String(resumed.output?.error || "Workflow execution failed.");
          const out = resumed.output?.result;
          if (out) setLiveOutput(String(out));
          setToast({
            kind: "err",
            text: `Run failed: ${errMsg}`,
          });
          setPendingApproval(null);
        } else {
          if (action !== "reject") setNodeStatus(prevApprovalNodeId, "completed");
          const out = resumed.output?.result;
          if (out) setLiveOutput(String(out));
          const devArtifacts = extractArtifacts(resumed.output?.artifacts);
          if (devArtifacts.length > 0) setLiveArtifacts(devArtifacts);
          setToast({
            kind: "ok",
            text: `Resumed (${action}) & completed: ${resumed.total_tokens} tokens ($${Number(resumed.total_cost_usd).toFixed(6)})`,
          });
          setPendingApproval(null);
        }
        setRunSummary(resumed.total_tokens, Number(resumed.total_cost_usd), false);
      }
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to resume approval",
      });
    } finally {
      setResuming(false);
    }
  }

  async function persistWorkflow(asCopy: boolean): Promise<boolean> {
    if (!getStoredToken()) {
      setToast({
        kind: "err",
        text: "Sign in first (top-right Sign In button) to save workflows to Supabase.",
      });
      return false;
    }
    const exported = exportDefinition();
    if (!exported.ok) {
      setToast({ kind: "err", text: `Cannot save invalid graph: ${exported.error}` });
      return false;
    }
    const baseName = workflowName.trim() || "Untitled Workflow";
    setSaving(true);
    try {
      if (!asCopy && UUID_REGEX.test(activeWorkflowId)) {
        const updated = await updateWorkflow(activeWorkflowId, {
          name: baseName,
          definition: exported.definition,
        });
        markSaved();
        window.dispatchEvent(new CustomEvent("workflow:saved"));
        setToast({
          kind: "ok",
          text: `Saved '${updated.name}' (v${updated.version}) to Supabase!`,
        });
      } else {
        const created = await createWorkflow({
          name: asCopy ? `${baseName} (Copy)` : baseName,
          definition: exported.definition,
        });
        loadSavedWorkflow({
          id: created.id,
          name: created.name,
          definition: created.definition,
        });
        markSaved();
        window.dispatchEvent(new CustomEvent("workflow:saved"));
        router.replace(`/studio/${created.id}`);
        setToast({
          kind: "ok",
          text: asCopy
            ? `Saved copy '${created.name}' in Supabase!`
            : `Created & saved '${created.name}' in Supabase!`,
        });
      }
      return true;
    } catch (err) {
      setToast({
        kind: "err",
        text:
          err instanceof Error
            ? err.message
            : asCopy
              ? "Failed to save workflow copy"
              : "Failed to save workflow",
      });
      return false;
    } finally {
      setSaving(false);
    }
  }

  function handleSave() {
    return persistWorkflow(false);
  }

  function handleSaveAsCopy() {
    return persistWorkflow(true);
  }

  const saveHandlerRef = useRef<() => void>(() => {});
  saveHandlerRef.current = () => {
    if (!saving) {
      void handleSave();
    }
  };

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveHandlerRef.current();
      }
    }
    const onSaveRequest = () => saveHandlerRef.current();
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("workflow:save-request", onSaveRequest);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("workflow:save-request", onSaveRequest);
    };
  }, []);

  function handleDragOver(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    setIsDragOver(true);
  }

  function handleDragLeave(e: DragEvent<HTMLDivElement>) {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
      setIsDragOver(false);
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setIsDragOver(false);
    const position = screenToFlowPosition({ x: e.clientX, y: e.clientY });

    const rawPoolNode = e.dataTransfer.getData(DND_POOL_NODE_MIME);
    if (rawPoolNode) {
      try {
        const parsed = JSON.parse(rawPoolNode) as Partial<NodePoolRecord>;
        if (
          parsed &&
          typeof parsed.id === "string" &&
          typeof parsed.name === "string" &&
          typeof parsed.node_type === "string" &&
          isPoolNodeType(parsed.node_type) &&
          parsed.config !== null &&
          typeof parsed.config === "object" &&
          !Array.isArray(parsed.config)
        ) {
          addPoolNode(parsed as NodePoolRecord, position);
          return;
        }
      } catch {
        // Fall through to primitive node handling if pool payload is malformed.
      }
    }

    const rawType = e.dataTransfer.getData(DND_NODE_MIME);
    if (!isWorkflowNodeType(rawType)) return;
    addNode(rawType, position);
  }

  function handleResetRun() {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    simulationRunIdRef.current += 1;
    resetRunOverlay();
    setRunSummary(0, 0, false);
    setLiveOutput(null);
    setLiveArtifacts([]);
    setPendingApproval(null);
    setToast(null);
  }

  function handleAddAttachments(items: RunAttachment[]) {
    setAttachments((prev) => {
      const seen = new Set(prev.map((item) => item.id));
      const next = [...prev];
      for (const item of items) {
        if (!seen.has(item.id)) {
          seen.add(item.id);
          next.push(item);
        }
      }
      return next;
    });
  }

  function handleRemoveAttachment(id: string) {
    setAttachments((prev) => prev.filter((item) => item.id !== id));
  }

  async function handleLiveRun() {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    simulationRunIdRef.current += 1;

    const exported = exportDefinition();
    if (!exported.ok) {
      setToast({ kind: "err", text: exported.error });
      return;
    }

    const isSaved = Boolean(getStoredToken()) && UUID_REGEX.test(activeWorkflowId);
    if (isSaved && isDirty) {
      const savedOk = await persistWorkflow(false);
      if (!savedOk) return;
    }

    resetRunOverlay();
    setLiveOutput(null);
    setLiveArtifacts([]);
    setPendingApproval(null);
    setRunPanelExpanded(true);
    setRunSummary(0, 0, true);

    const runInput: Record<string, unknown> = {
      prompt: livePrompt,
      ...(attachments.length > 0 ? { attachments } : {}),
    };

    // If signed in and working on a saved Supabase workflow, persist run & steps to DB!
    if (isSaved) {
      setToast({ kind: "ok", text: "Executing saved workflow & recording run..." });
      try {
        const run = await executeWorkflowOnBackend(activeWorkflowId, runInput);
        for (const step of run.steps ?? []) {
          setNodeStatus(
            step.node_id,
            step.status === "failed"
              ? "failed"
              : step.status === "waiting_approval"
                ? "waiting_approval"
                : "completed",
          );
        }
        if (run.status === "waiting_for_approval" && run.interrupt_payload) {
          const pausedId = String(run.interrupt_payload.node_id || "");
          if (pausedId) setNodeStatus(pausedId, "waiting_approval");
          setLiveOutput(String(run.interrupt_payload.last_output || ""));
          openApprovalModal("saved", run.id, run.interrupt_payload);
          setToast({
            kind: "ok",
            text: `Saved run #${run.id.slice(0, 8)} paused at Human Approval (${pausedId}).`,
          });
        } else if (run.status === "failed") {
          const errMsg = String(run.output_payload?.error || "Workflow execution failed.");
          const out = run.output_payload?.result;
          if (out) setLiveOutput(String(out));
          setToast({
            kind: "err",
            text: `Saved run #${run.id.slice(0, 8)} failed: ${errMsg}`,
          });
        } else {
          const out = run.output_payload?.result;
          if (out) setLiveOutput(String(out));
          const savedArtifacts = extractArtifacts(run.output_payload?.artifacts);
          if (savedArtifacts.length > 0) setLiveArtifacts(savedArtifacts);
          setToast({
            kind: "ok",
            text: `Saved run #${run.id.slice(0, 8)} completed: ${run.total_tokens} tokens ($${Number(run.estimated_cost_usd).toFixed(6)}) — visible in Execution Runs!`,
          });
        }
        setRunSummary(run.total_tokens, Number(run.estimated_cost_usd), false);
        return;
      } catch (err) {
        setToast({
          kind: "err",
          text: err instanceof Error ? err.message : "Live execution failed",
        });
        setRunSummary(0, 0, false);
        return;
      }
    }

    setToast({ kind: "ok", text: "Running live LangGraph workflow..." });

    const abortController = new AbortController();
    streamAbortRef.current = abortController;

    let latestTokens = 0;
    let latestCost = 0;
    try {
      await streamDevWorkflowRun(
        exported.definition,
        runInput,
        (event, data) => {
          if (event === "node_completed") {
            const nodeId = String(data.node_id || "");
            if (nodeId) setNodeStatus(nodeId, "completed");
            if (typeof data.total_tokens === "number") latestTokens = data.total_tokens;
            if (typeof data.total_cost_usd === "number") latestCost = data.total_cost_usd;
            if (typeof data.last_output === "string" && data.last_output) {
              setLiveOutput(data.last_output);
            }
            const stepArtifacts = extractArtifacts(data.artifacts);
            if (stepArtifacts.length > 0) {
              setLiveArtifacts((prev) => mergeArtifacts(prev, stepArtifacts));
            }
            setRunSummary(latestTokens, latestCost, true);
          } else if (event === "human_approval_required") {
            const intr = data.interrupt as Record<string, unknown> | undefined;
            const threadId = String(data.thread_id || "");
            const nodeId = String(intr?.node_id || "");
            if (nodeId) setNodeStatus(nodeId, "waiting_approval");
            if (intr && threadId) {
              openApprovalModal("dev", threadId, intr);
            }
            setToast({
              kind: "ok",
              text: `Paused at Human Approval (${nodeId}) — waiting for your decision.`,
            });
          } else if (event === "run_completed") {
            const out = data.output as Record<string, unknown> | undefined;
            if (out?.result) setLiveOutput(String(out.result));
            const finalArtifacts = extractArtifacts(out?.artifacts);
            if (finalArtifacts.length > 0) {
              setLiveArtifacts(finalArtifacts);
            }
            latestTokens = Number(data.total_tokens ?? latestTokens);
            latestCost = Number(data.total_cost_usd ?? latestCost);
            setToast({
              kind: "ok",
              text: `Live run completed: ${latestTokens} tokens ($${latestCost.toFixed(6)})`,
            });
          } else if (event === "run_failed") {
            setToast({ kind: "err", text: `Run failed: ${String(data.error || "Unknown error")}` });
          }
        },
        abortController.signal,
      );
    } catch (err) {
      if (abortController.signal.aborted || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Live execution failed",
      });
    } finally {
      if (streamAbortRef.current === abortController) {
        streamAbortRef.current = null;
        setRunSummary(latestTokens, latestCost, false);
      }
    }
  }

  async function handleValidate() {
    const exported = exportDefinition();
    if (!exported.ok) {
      setToast({ kind: "err", text: `Zod error: ${exported.error}` });
      return;
    }
    try {
      const res = await validateWorkflowOnBackend(exported.definition);
      setToast({
        kind: "ok",
        text: `Valid graph (${res.node_count} nodes, ${res.edge_count} edges, limit=${res.recursion_limit})`,
      });
    } catch (err) {
      if (err instanceof TypeError) {
        setToast({
          kind: "ok",
          text: `Zod schema valid (${exported.definition.nodes.length} nodes). Start backend API for server-side check.`,
        });
      } else {
        setToast({
          kind: "err",
          text: err instanceof Error ? err.message : "Validation failed.",
        });
      }
    }
  }

  async function handleDryRunPreview() {
    const exported = exportDefinition();
    if (!exported.ok) {
      setToast({ kind: "err", text: exported.error });
      return;
    }
    const simId = ++simulationRunIdRef.current;
    resetRunOverlay();
    setRunSummary(0, 0, true);
    setToast({ kind: "ok", text: "Simulating live LangGraph execution overlay..." });

    let tokens = 0;
    let cost = 0;
    for (const node of exported.definition.nodes) {
      if (simulationRunIdRef.current !== simId) return;
      setNodeStatus(node.id, node.type === "human_approval" ? "waiting_approval" : "running");
      await new Promise((r) => setTimeout(r, 420));
      if (simulationRunIdRef.current !== simId) return;
      if (node.type === "agent" || node.type === "supervisor") {
        tokens += 320;
        cost = Number((cost + 0.0012).toFixed(6));
      }
      setNodeStatus(node.id, "completed");
      setRunSummary(tokens, cost, true);
    }
    if (simulationRunIdRef.current !== simId) return;
    setRunSummary(tokens, cost, false);
    setToast({ kind: "ok", text: `Preview completed: ${tokens} tokens ($${cost.toFixed(4)})` });
  }

  const isSavedRecord = UUID_REGEX.test(activeWorkflowId);
  const showSavedState = !isDirty && isSavedRecord;

  return (
    <div className="relative flex h-full min-h-0 flex-1 flex-col bg-[#0b0f19]">
      {/* Studio Single-Row Top Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-950/90 px-4 py-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setRunPanelExpanded((prev) => !prev)}
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition ${
              runPanelExpanded
                ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-200 hover:bg-emerald-900/40"
                : "border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-600 hover:text-slate-100"
            }`}
          >
            <TerminalSquare className="h-3.5 w-3.5 text-emerald-400" />
            <span>Run Panel</span>
            {attachments.length > 0 && (
              <span className="rounded-full bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-sky-300">
                {attachments.length}
              </span>
            )}
            {(Boolean(liveOutput) || liveArtifacts.length > 0) && (
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
            )}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="hidden items-center gap-3 rounded-md border border-slate-800 bg-slate-900 px-3 py-1 text-xs text-slate-300 md:flex">
            <span>Tokens: {totalTokens}</span>
            <span className="text-emerald-400">Est. ${totalCostUsd.toFixed(4)}</span>
          </div>

          <button
            type="button"
            onClick={handleResetRun}
            title="Reset live status"
            aria-label="Reset live status"
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            <RotateCcw className="h-3.5 w-3.5" />
          </button>

          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-semibold disabled:opacity-50 ${
              showSavedState
                ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-300 hover:bg-emerald-900/40"
                : "border-sky-500/50 bg-sky-950/50 text-sky-200 hover:bg-sky-900/60"
            }`}
          >
            <Save className="h-3.5 w-3.5" />
            {saving ? "Saving..." : showSavedState ? "Saved" : "Save"}
            {isDirty && <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />}
          </button>

          {isSavedRecord && (
            <button
              type="button"
              disabled={saving}
              onClick={handleSaveAsCopy}
              title="Save as Copy"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:border-sky-500 hover:text-sky-300 disabled:opacity-50"
            >
              <CopyPlus className="h-3.5 w-3.5" />
              Copy
            </button>
          )}

          <button
            type="button"
            onClick={handleValidate}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-emerald-500 hover:text-emerald-300"
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            Validate JSON
          </button>

          <button
            type="button"
            disabled={isRunning}
            onClick={handleDryRunPreview}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            Simulate
          </button>

          <button
            type="button"
            disabled={isRunning}
            onClick={handleLiveRun}
            className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
          >
            <Zap className="h-3.5 w-3.5" />
            {isRunning ? "Running..." : "Run Live"}
          </button>
        </div>
      </div>

      {toast && (
        <div
          className={`flex items-center justify-between gap-2 border-b px-4 py-1.5 text-xs ${
            toast.kind === "ok"
              ? "border-emerald-500/30 bg-emerald-950/50 text-emerald-300"
              : "border-rose-500/30 bg-rose-950/50 text-rose-300"
          }`}
        >
          <span>{toast.text}</span>
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="Dismiss notification"
            className="shrink-0 rounded p-0.5 text-current opacity-75 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* React Flow Canvas */}
      <div
        className={`relative min-h-0 flex-1 transition-shadow ${
          isDragOver ? "ring-2 ring-inset ring-sky-500/40" : ""
        }`}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onNodeClick={(_, node) => selectNode(node.id)}
          onPaneClick={() => selectNode(null)}
          deleteKeyCode={["Backspace", "Delete"]}
          colorMode="dark"
          fitView
          proOptions={{ hideAttribution: true }}
        >
          <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="#1e293b" />
          <Controls />
          <MiniMap nodeColor="#38bdf8" maskColor="rgba(11, 15, 25, 0.75)" />
        </ReactFlow>
      </div>

      <RunStudioPanel
        prompt={livePrompt}
        onPromptChange={setLivePrompt}
        attachments={attachments}
        onAddAttachments={handleAddAttachments}
        onRemoveAttachment={handleRemoveAttachment}
        output={liveOutput}
        artifacts={liveArtifacts}
        isRunning={isRunning}
        totalTokens={totalTokens}
        totalCostUsd={totalCostUsd}
        expanded={runPanelExpanded}
        onToggleExpanded={() => setRunPanelExpanded((prev) => !prev)}
        onRun={() => void handleLiveRun()}
        onReset={handleResetRun}
      />

      {pendingApproval && (
        <HumanApprovalModal
          pending={pendingApproval}
          submitting={resuming}
          onDecision={(action, edited) => void handleApprovalDecision(action, edited)}
          onClose={() => setPendingApproval(null)}
        />
      )}
    </div>
  );
}

export function WorkflowCanvas() {
  return (
    <ReactFlowProvider>
      <WorkflowCanvasInner />
    </ReactFlowProvider>
  );
}
