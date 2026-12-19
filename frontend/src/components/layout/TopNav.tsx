"use client";

import { AlertTriangle, Check, ChevronDown, FilePlus2, LogIn, LogOut, Trash2, User } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import {
  clearStoredToken,
  deleteWorkflowRecord,
  getMe,
  getStoredToken,
  listWorkflows,
  UserMeRecord,
  WorkflowRecord,
} from "@/lib/api";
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
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const stored = window.localStorage.getItem(LAST_WORKFLOW_STORAGE_KEY);
    if (stored) setLastWorkflowId(stored);
    void getMe().then(setUser);
  }, [pathname]);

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

  useEffect(() => {
    if (!deleteModalOpen) return;
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !deleting) {
        setDeleteModalOpen(false);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [deleteModalOpen, deleting]);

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
    router.push(`/studio/${id}`);
  }

  function handleNewWorkflow() {
    if (
      isDirty &&
      !window.confirm("You have unsaved changes. Start a new blank workflow anyway?")
    ) {
      return;
    }
    createNewWorkflow();
    setMenuOpen(false);
    router.push("/studio/new");
  }

  function handleSignOut() {
    clearStoredToken();
    setUser(null);
    setSavedWorkflows([]);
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
    <header className="relative z-40 flex h-14 items-center justify-between border-b border-slate-800 bg-slate-950/90 px-6">
      <div className="flex items-center gap-3">
        <Link href="/" className="flex items-center gap-2.5 font-semibold tracking-tight">
          <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-sky-600 text-xs font-bold text-white">
            MA
          </span>
          <span className="text-sm text-slate-100">Multi-Agent Orchestrator</span>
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
                      <span>+ New Blank Workflow</span>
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

      <nav className="flex items-center gap-5 text-xs font-medium text-slate-300">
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

      {deleteModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
          onClick={() => {
            if (!deleting) setDeleteModalOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-workflow-title"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-xl border border-slate-800 bg-slate-950 p-5 shadow-2xl"
          >
            <div className="flex items-start gap-3">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-rose-500/30 bg-rose-500/10">
                <AlertTriangle className="h-5 w-5 text-rose-400" />
              </div>
              <div className="min-w-0 flex-1">
                <h2 id="delete-workflow-title" className="text-sm font-semibold text-slate-100">
                  Workflow&apos;u Sil
                </h2>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  <span className="font-medium text-slate-200">
                    &ldquo;{workflowName || "Untitled Workflow"}&rdquo;
                  </span>{" "}
                  workflow&apos;unu silmek istediğinize emin misiniz? Bu işlem geri alınamaz.
                </p>
              </div>
            </div>

            {deleteError && (
              <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-950/60 px-3 py-2 text-xs text-rose-300">
                {deleteError}
              </div>
            )}

            <div className="mt-5 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={deleting}
                onClick={() => setDeleteModalOpen(false)}
                className="rounded-md border border-slate-700 bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
              >
                Hayır
              </button>
              <button
                type="button"
                disabled={deleting}
                onClick={() => void handleConfirmDelete()}
                className="rounded-md bg-rose-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-rose-500 disabled:opacity-50"
              >
                {deleting ? "Siliniyor..." : "Evet, Sil"}
              </button>
            </div>
          </div>
        </div>
      )}
    </header>
  );
}
