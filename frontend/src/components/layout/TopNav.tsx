"use client";

import { Check, ChevronDown, FilePlus2, LogIn, LogOut, Trash2, User } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ConfirmModal } from "@/components/ui/ConfirmModal";
import {
  clearStoredToken,
  deleteWorkflowRecord,
  getMe,
  getStoredToken,
  listWorkflows,
  UserMeRecord,
  WorkflowRecord,
} from "@/lib/api";
import { useIntegrationsStore } from "@/stores/integrationsStore";
import { useKnowledgeStore } from "@/stores/knowledgeStore";
import { useNodePoolStore } from "@/stores/nodePoolStore";
import {
  LAST_WORKFLOW_STORAGE_KEY,
  useWorkflowStore,
  WORKFLOW_TEMPLATES,
} from "@/stores/workflowStore";

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function TopNav() {
  const pathname = usePathname();
  const router = useRouter();
  const activeWorkflowId = useWorkflowStore((s) => s.activeWorkflowId);
  const workflowName = useWorkflowStore((s) => s.workflowName);
  const setWorkflowName = useWorkflowStore((s) => s.setWorkflowName);
  const isDirty = useWorkflowStore((s) => s.isDirty);
  const createNewWorkflow = useWorkflowStore((s) => s.createNewWorkflow);

  const [lastWorkflowId, setLastWorkflowId] = useState<string>("starter");
  const [user, setUser] = useState<UserMeRecord | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [savedWorkflows, setSavedWorkflows] = useState<WorkflowRecord[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [newWorkflowConfirmOpen, setNewWorkflowConfirmOpen] = useState(false);
  const [pendingSwitchId, setPendingSwitchId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const stored = window.localStorage.getItem(LAST_WORKFLOW_STORAGE_KEY);
    if (stored) setLastWorkflowId(stored);
    void getMe()
      .then(setUser)
      .catch(() => setUser(null));
  }, [pathname]);

  useEffect(() => {
    function handleAuthExpired() {
      clearStoredToken();
      useIntegrationsStore.getState().reset();
      useWorkflowStore.getState().reset();
      useNodePoolStore.getState().reset();
      useKnowledgeStore.getState().reset();
      setUser(null);
      setSavedWorkflows([]);
      window.dispatchEvent(new CustomEvent("auth:changed"));
      if (window.location.pathname !== "/auth") {
        router.push("/auth");
      }
    }
    window.addEventListener("auth:expired", handleAuthExpired);
    return () => window.removeEventListener("auth:expired", handleAuthExpired);
  }, [router]);

  useEffect(() => {
    if (activeWorkflowId) {
      setLastWorkflowId(activeWorkflowId);
    }
  }, [activeWorkflowId]);

  useEffect(() => {
    function handleOutsideClick(e: MouseEvent) {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    }
    if (menuOpen) {
      document.addEventListener("mousedown", handleOutsideClick);
    }
    return () => document.removeEventListener("mousedown", handleOutsideClick);
  }, [menuOpen]);

  useEffect(() => {
    function handleWorkflowSaved() {
      if (!getStoredToken()) return;
      void listWorkflows()
        .then(setSavedWorkflows)
        .catch(() => {});
    }
    window.addEventListener("workflow:saved", handleWorkflowSaved);
    return () => window.removeEventListener("workflow:saved", handleWorkflowSaved);
  }, []);

  async function toggleSwitcher() {
    const nextOpen = !menuOpen;
    setMenuOpen(nextOpen);
    if (nextOpen && getStoredToken()) {
      setLoadingList(true);
      try {
        const rows = await listWorkflows();
        setSavedWorkflows(rows);
      } catch {
        setSavedWorkflows([]);
      } finally {
        setLoadingList(false);
      }
    }
  }

  function handleSelectWorkflow(id: string) {
    setMenuOpen(false);
    if (id === activeWorkflowId) return;
    if (isDirty) {
      setPendingSwitchId(id);
      return;
    }
    router.push(`/studio/${id}`);
  }

  function handleConfirmSwitchWorkflow() {
    if (!pendingSwitchId) return;
    const targetId = pendingSwitchId;
    setPendingSwitchId(null);
    router.push(`/studio/${targetId}`);
  }

  function handleNewWorkflow() {
    if (isDirty) {
      setMenuOpen(false);
      setNewWorkflowConfirmOpen(true);
      return;
    }
    createNewWorkflow();
    setMenuOpen(false);
    router.push("/studio/new");
  }

  function handleConfirmNewWorkflow() {
    setNewWorkflowConfirmOpen(false);
    createNewWorkflow();
    router.push("/studio/new");
  }

  function handleSignOut() {
    clearStoredToken();
    useIntegrationsStore.getState().reset();
    useWorkflowStore.getState().reset();
    useNodePoolStore.getState().reset();
    useKnowledgeStore.getState().reset();
    setUser(null);
    setSavedWorkflows([]);
    window.dispatchEvent(new CustomEvent("auth:changed"));
    router.push("/");
    router.refresh();
  }

  const isStudio = pathname.startsWith("/studio");
  const isSavedWorkflow = UUID_REGEX.test(activeWorkflowId) && Boolean(user);

  async function handleConfirmDelete() {
    if (!isSavedWorkflow || deleting) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await deleteWorkflowRecord(activeWorkflowId);
      setSavedWorkflows((prev) => prev.filter((wf) => wf.id !== activeWorkflowId));
      setDeleteModalOpen(false);
      createNewWorkflow();
      router.replace("/studio/new");
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Failed to delete workflow");
    } finally {
      setDeleting(false);
    }
  }
  const statusDotClass = isDirty
    ? "bg-amber-400"
    : UUID_REGEX.test(activeWorkflowId)
      ? "bg-emerald-400"
      : "bg-slate-400";
  const statusDotTitle = isDirty
    ? "Unsaved changes"
    : UUID_REGEX.test(activeWorkflowId)
      ? "Saved"
      : "Unsaved draft / template";

  return (
    <header className="relative z-40 flex h-14 items-center justify-between gap-4 border-b border-slate-800 bg-slate-950/90 px-6">
      <div className="flex min-w-0 items-center gap-3">
        <Link href="/" className="flex items-center gap-2.5 font-semibold tracking-tight">
          <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-sky-600 text-xs font-bold text-white">
            MA
          </span>
          <span className={isStudio ? "hidden text-sm text-slate-100 xl:inline" : "text-sm text-slate-100"}>
            Multi-Agent Orchestrator
          </span>
        </Link>

        {isStudio && (
          <>
            <span className="text-slate-600">/</span>
            <div ref={dropdownRef} className="relative">
              <div className="flex h-8 items-center overflow-hidden rounded-md border border-slate-800 bg-slate-900">
                <div className="flex items-center gap-2 pl-2.5 pr-2">
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${statusDotClass}`}
                    title={statusDotTitle}
                  />
                  <input
                    type="text"
                    value={workflowName}
                    onChange={(e) => setWorkflowName(e.target.value)}
                    aria-label="Workflow name"
                    className="w-40 bg-transparent text-xs font-semibold text-slate-100 focus:outline-none"
                  />
                </div>
                <button
                  type="button"
                  onClick={() => void toggleSwitcher()}
                  title="Switch workflow"
                  aria-label="Switch workflow"
                  className="inline-flex h-full items-center justify-center border-l border-slate-800 bg-slate-800/40 px-2.5 text-slate-300 transition hover:bg-slate-800 hover:text-white"
                >
                  <ChevronDown
                    className={`h-4 w-4 transition-transform ${menuOpen ? "rotate-180" : ""}`}
                  />
                </button>
              </div>

              {menuOpen && (
                <div className="absolute left-0 top-full mt-1.5 w-72 overflow-hidden rounded-xl border border-slate-800 bg-slate-950 shadow-2xl">
                  <div className="border-b border-slate-800 p-1.5">
                    <button
                      type="button"
                      onClick={handleNewWorkflow}
                      className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-medium text-sky-300 transition hover:bg-slate-800/80"
                    >
                      <FilePlus2 className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                      <span>New Blank Workflow</span>
                    </button>
                  </div>

                  {user && (
                    <div className="border-b border-slate-800 p-1.5">
                      <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-emerald-400">
                        Saved Workflows (Supabase)
                      </div>
                      {loadingList ? (
                        <div className="px-2.5 py-2 text-xs text-slate-500">Loading...</div>
                      ) : savedWorkflows.length === 0 ? (
                        <div className="px-2.5 py-2 text-xs text-slate-500">
                          No saved workflows yet
                        </div>
                      ) : (
                        <div className="max-h-52 overflow-y-auto">
                          {savedWorkflows.map((wf) => (
                            <button
                              key={wf.id}
                              type="button"
                              onClick={() => handleSelectWorkflow(wf.id)}
                              className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-slate-200 transition hover:bg-slate-800/80"
                            >
                              <div className="min-w-0 flex-1">
                                <div className="truncate font-medium">{wf.name}</div>
                                <div className="text-[10px] text-slate-500">
                                  v{wf.version} · {wf.definition.nodes.length} nodes
                                </div>
                              </div>
                              {activeWorkflowId === wf.id && (
                                <Check className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                              )}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="p-1.5">
                    <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                      Starter Templates
                    </div>
                    {Object.entries(WORKFLOW_TEMPLATES).map(([id, tpl]) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => handleSelectWorkflow(id)}
                        className="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-slate-300 transition hover:bg-slate-800/80"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-medium">{tpl.name}</div>
                          <div className="text-[10px] text-slate-500">
                            {tpl.definition.nodes.length} nodes
                          </div>
                        </div>
                        {activeWorkflowId === id && (
                          <Check className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={handleNewWorkflow}
              title="New blank workflow"
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-sky-500/60 hover:bg-slate-800 hover:text-white"
            >
              <FilePlus2 className="h-3.5 w-3.5 text-sky-400" />
              New
            </button>

            <button
              type="button"
              disabled={!isSavedWorkflow}
              onClick={() => {
                setDeleteError(null);
                setDeleteModalOpen(true);
              }}
              title={
                isSavedWorkflow ? "Delete this workflow" : "Only saved workflows can be deleted"
              }
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-300 transition hover:border-rose-500/60 hover:bg-rose-950/50 hover:text-rose-200 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Trash2 className="h-3.5 w-3.5 text-rose-400" />
              Delete
            </button>
          </>
        )}
      </div>

      <nav className="flex shrink-0 items-center gap-5 whitespace-nowrap text-xs font-medium text-slate-300">
        <Link href="/" className={pathname === "/" ? "text-sky-400" : "hover:text-sky-400"}>
          Dashboard
        </Link>
        <Link
          href={`/studio/${lastWorkflowId}`}
          className={isStudio ? "text-sky-400" : "hover:text-sky-400"}
        >
          Visual Studio
        </Link>
        <Link
          href="/knowledge"
          className={pathname.startsWith("/knowledge") ? "text-sky-400" : "hover:text-sky-400"}
        >
          Knowledge Base
        </Link>
        <Link
          href="/runs"
          className={pathname === "/runs" ? "text-sky-400" : "hover:text-sky-400"}
        >
          Execution Runs
        </Link>

        {user ? (
          <div className="flex items-center gap-2 border-l border-slate-800 pl-4">
            <span className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-2.5 py-1 text-slate-200">
              <User className="h-3.5 w-3.5 text-emerald-400" />
              {user.full_name}
            </span>
            <button
              type="button"
              onClick={handleSignOut}
              title="Sign Out"
              aria-label="Sign out"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-slate-300 hover:border-rose-500/50 hover:text-rose-300"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        ) : (
          <Link
            href="/auth"
            className="inline-flex items-center gap-1.5 rounded-md bg-sky-600 px-3 py-1.5 font-semibold text-white hover:bg-sky-500"
          >
            <LogIn className="h-3.5 w-3.5" />
            Sign In
          </Link>
        )}
      </nav>

      <ConfirmModal
        open={deleteModalOpen}
        title="Delete Workflow"
        description={
          <>
            Are you sure you want to delete{" "}
            <span className="font-medium text-slate-200">
              &ldquo;{workflowName || "Untitled Workflow"}&rdquo;
            </span>
            ? This action cannot be undone.
          </>
        }
        confirmLabel={deleting ? "Deleting..." : "Delete"}
        cancelLabel="Cancel"
        variant="danger"
        busy={deleting}
        error={deleteError}
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => setDeleteModalOpen(false)}
      />

      <ConfirmModal
        open={newWorkflowConfirmOpen}
        title="Unsaved Changes"
        description="You have unsaved changes. Start a new blank workflow anyway?"
        confirmLabel="Start Blank Workflow"
        cancelLabel="Cancel"
        variant="warning"
        onConfirm={handleConfirmNewWorkflow}
        onCancel={() => setNewWorkflowConfirmOpen(false)}
      />

      <ConfirmModal
        open={Boolean(pendingSwitchId)}
        title="Unsaved Changes"
        description="You have unsaved changes. Switch workflows anyway?"
        confirmLabel="Switch Workflow"
        cancelLabel="Cancel"
        variant="warning"
        onConfirm={handleConfirmSwitchWorkflow}
        onCancel={() => setPendingSwitchId(null)}
      />
    </header>
  );
}
