"use client";

import {
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  Layers,
  Loader2,
  PlusCircle,
  Send,
  Sparkles,
} from "lucide-react";
import { useRouter } from "next/navigation";
import {
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
  useEffect,
  useRef,
  useState,
} from "react";

import { GoogleCalendarConnect } from "@/components/copilot/GoogleCalendarConnect";
import {
  generateWorkflowWithCopilot,
  type ReusedPoolNodeSummary,
  type ReusedWorkflowSummary,
} from "@/lib/api";
import { useWorkflowStore } from "@/stores/workflowStore";

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  reusedWorkflow?: ReusedWorkflowSummary | null;
  reusedPoolNodes?: ReusedPoolNodeSummary[];
  sourcePrompt?: string;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const DEFAULT_PANEL_HEIGHT = 210;
const MIN_PANEL_HEIGHT = 150;
const MAX_TEXTAREA_HEIGHT = 112;

export function CopilotPanel() {
  const router = useRouter();
  const { activeWorkflowId, nodes, edges, exportDefinition, loadDefinition } =
    useWorkflowStore();
  const [prompt, setPrompt] = useState("");
  const [copilotModel, setCopilotModel] = useState("deepseek-chat");
  const [loading, setLoading] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [height, setHeight] = useState(DEFAULT_PANEL_HEIGHT);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      role: "assistant",
      content:
        "Describe the multi-agent workflow you want to build (e.g. 'Build a support triage supervisor with RAG researcher and human approval').",
    },
  ]);

  const bottomRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const resizeCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      resizeCleanupRef.current?.();
    };
  }, []);

  useEffect(() => {
    if (!collapsed) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages.length, loading, collapsed]);

  function startResize(e: MouseEvent<HTMLDivElement>) {
    e.preventDefault();
    resizeCleanupRef.current?.();

    const startY = e.clientY;
    const startHeight = height;

    const handleMouseMove = (moveEvent: globalThis.MouseEvent) => {
      const maxHeight = Math.max(240, Math.round(window.innerHeight * 0.55));
      const nextHeight = startHeight + (startY - moveEvent.clientY);
      setHeight(Math.min(maxHeight, Math.max(MIN_PANEL_HEIGHT, nextHeight)));
    };

    const cleanup = () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
      resizeCleanupRef.current = null;
    };

    const handleMouseUp = () => {
      cleanup();
    };

    window.addEventListener("mousemove", handleMouseMove);
    window.addEventListener("mouseup", handleMouseUp);
    resizeCleanupRef.current = cleanup;
  }

  async function submitPrompt(promptText?: string, options?: { forceNew?: boolean }) {
    const isDirectSubmit = promptText === undefined;
    const trimmed = (promptText ?? prompt).trim();
    if (!trimmed || loading) return;

    setMessages((prev) => [...prev, { role: "user", content: trimmed }]);
    if (isDirectSubmit) {
      setPrompt("");
      if (textareaRef.current) {
        textareaRef.current.style.height = "auto";
      }
    }
    setLoading(true);

    try {
      const isBlankCanvas = nodes.length <= 2 && edges.length === 0;
      const currentWorkflowId = UUID_REGEX.test(activeWorkflowId)
        ? activeWorkflowId
        : undefined;
      const current = exportDefinition();
      const res = await generateWorkflowWithCopilot({
        prompt: trimmed,
        provider: "deepseek",
        model: copilotModel,
        existing_workflow: !isBlankCanvas && current.ok ? current.definition : undefined,
        current_workflow_id: currentWorkflowId,
        force_new: options?.forceNew ?? false,
      });

      const generatedWorkflow = res.workflow;
      if (res.action === "reuse_workflow" && res.reused_workflow) {
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: res.explanation,
            reusedWorkflow: res.reused_workflow,
            sourcePrompt: trimmed,
          },
        ]);
      } else if (generatedWorkflow) {
        loadDefinition(generatedWorkflow);
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: `${res.explanation}\n\nLoaded ${generatedWorkflow.nodes.length} nodes (${res.attempts} attempt, ${res.total_tokens} tokens).`,
            reusedPoolNodes: res.reused_pool_nodes ?? [],
          },
        ]);
      } else {
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: res.explanation,
          },
        ]);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Copilot request failed";
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: `Backend Copilot unavailable (${msg}). Sign in and start FastAPI on :8000 to generate live graphs.`,
        },
      ]);
    } finally {
      setLoading(false);
    }
  }

  function handleFormSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    void submitPrompt();
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submitPrompt();
    }
  }

  return (
    <section
      className="flex shrink-0 flex-col border-t border-slate-800 bg-slate-950/95"
      style={collapsed ? undefined : { height }}
    >
      {!collapsed && (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label="Resize AI Copilot panel"
          onMouseDown={startResize}
          className="h-1.5 w-full cursor-row-resize bg-transparent transition-colors hover:bg-sky-500/40"
        />
      )}

      <div className="flex h-10 shrink-0 items-center justify-between border-b border-slate-800/80 px-4">
        <div className="flex items-center gap-2.5">
          <Sparkles className="h-4 w-4 text-amber-400" />
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            AI COPILOT
          </h2>
          <select
            value={copilotModel}
            onChange={(e) => setCopilotModel(e.target.value)}
            aria-label="AI Copilot model"
            className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-200 focus:border-sky-500 focus:outline-none"
          >
            <option value="deepseek-chat">deepseek-chat</option>
            <option value="deepseek-reasoner">deepseek-reasoner</option>
          </select>
        </div>

        <button
          type="button"
          onClick={() => setCollapsed((prev) => !prev)}
          aria-expanded={!collapsed}
          className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100"
        >
          {collapsed ? (
            <>
              <ChevronUp className="h-3.5 w-3.5" />
              <span>Expand</span>
            </>
          ) : (
            <>
              <ChevronDown className="h-3.5 w-3.5" />
              <span>Hide</span>
            </>
          )}
        </button>
      </div>

      {!collapsed && (
        <>
          <div className="flex-1 space-y-2.5 overflow-y-auto px-4 py-3 text-xs">
            {messages.map((m, idx) => (
              <div
                key={idx}
                className={
                  m.role === "user"
                    ? "ml-auto max-w-[80%] rounded-lg border border-sky-500/30 bg-sky-600/20 px-3 py-2 text-sky-100 whitespace-pre-wrap break-words"
                    : "mr-auto max-w-[85%] rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-300 whitespace-pre-wrap break-words"
                }
              >
                <div>{m.content}</div>

                {m.reusedWorkflow && (
                  <div className="mt-2.5 rounded-lg border border-emerald-500/35 bg-emerald-950/30 p-2.5">
                    <p className="text-[11px] font-semibold text-emerald-200">
                      Existing Workflow Match: {m.reusedWorkflow.name}
                    </p>
                    {m.reusedWorkflow.description && (
                      <p className="mt-1 text-[11px] text-slate-300">
                        {m.reusedWorkflow.description}
                      </p>
                    )}
                    <div className="mt-2.5 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => router.push(`/studio/${m.reusedWorkflow!.id}`)}
                        className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-emerald-500"
                      >
                        <ArrowUpRight className="h-3 w-3" />
                        Open Workflow
                      </button>
                      <button
                        type="button"
                        disabled={loading || !m.sourcePrompt}
                        onClick={() => {
                          if (m.sourcePrompt) {
                            void submitPrompt(m.sourcePrompt, { forceNew: true });
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 transition-colors hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <PlusCircle className="h-3 w-3" />
                        Create New Anyway
                      </button>
                    </div>
                  </div>
                )}

                {m.reusedPoolNodes && m.reusedPoolNodes.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {m.reusedPoolNodes.map((pn) => (
                      <span
                        key={`${pn.pool_node_id}-${pn.canvas_node_id}`}
                        className="inline-flex items-center gap-1 rounded-full border border-cyan-500/40 bg-cyan-950/50 px-2 py-0.5 text-[10px] font-medium text-cyan-200"
                      >
                        <Layers className="h-2.5 w-2.5 text-cyan-400" />
                        Reused from pool: {pn.name}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
            {loading && (
              <div className="mr-auto flex max-w-[85%] items-center gap-2 rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-300">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-400" />
                <span>Generating workflow...</span>
              </div>
            )}
            <GoogleCalendarConnect />
            <div ref={bottomRef} />
          </div>

          <form onSubmit={handleFormSubmit} className="shrink-0 border-t border-slate-800/80 px-4 py-2.5">
            <div className="flex items-end gap-2">
              <textarea
                ref={textareaRef}
                rows={1}
                value={prompt}
                onChange={(e) => {
                  setPrompt(e.target.value);
                  const el = e.currentTarget;
                  el.style.height = "auto";
                  el.style.height = `${Math.min(el.scrollHeight, MAX_TEXTAREA_HEIGHT)}px`;
                }}
                onKeyDown={handleKeyDown}
                placeholder="Describe your workflow..."
                className="max-h-28 flex-1 resize-none overflow-y-auto rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs leading-relaxed text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
              <button
                type="submit"
                disabled={!prompt.trim() || loading}
                aria-label="Send prompt"
                className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-sky-600 text-white transition-colors hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" />
              </button>
            </div>
            <p className="mt-1 text-[10px] text-slate-500">
              Enter to send · Shift+Enter for new line
            </p>
          </form>
        </>
      )}
    </section>
  );
}
