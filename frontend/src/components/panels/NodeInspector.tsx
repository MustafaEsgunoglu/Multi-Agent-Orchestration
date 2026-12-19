"use client";

import {
  AlertTriangle,
  BookmarkPlus,
  Pencil,
  SlidersHorizontal,
  Trash2,
  Unlink,
} from "lucide-react";
import Link from "next/link";
import { type FormEvent, useEffect, useState } from "react";

import { isPoolNodeType } from "@/components/canvas/nodeMeta";
import { PoolNodeModal } from "@/components/panels/PoolNodeModal";
import { getStoredToken } from "@/lib/api";
import {
  PROVIDER_LABELS,
  PROVIDER_MODELS,
  TOOL_KINDS,
  getCollectionColorMeta,
} from "@/lib/uiConstants";
import { useKnowledgeStore } from "@/stores/knowledgeStore";
import { useNodePoolStore } from "@/stores/nodePoolStore";
import { useWorkflowStore } from "@/stores/workflowStore";

export function NodeInspector() {
  const {
    nodes,
    selectedNodeId,
    updateNodeData,
    deleteNode,
    linkNodeToPool,
    unlinkNodeFromPool,
    recursionLimit,
    setRecursionLimit,
  } = useWorkflowStore();
  const poolItems = useNodePoolStore((s) => s.items);
  const createItem = useNodePoolStore((s) => s.createItem);
  const collections = useKnowledgeStore((s) => s.collections);
  const fetchCollections = useKnowledgeStore((s) => s.fetchCollections);

  const [editModalOpen, setEditModalOpen] = useState(false);
  const [hasToken, setHasToken] = useState(false);
  const [showSaveForm, setShowSaveForm] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [saveDescription, setSaveDescription] = useState("");
  const [saveTags, setSaveTags] = useState("");
  const [savingToPool, setSavingToPool] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (getStoredToken()) {
      void fetchCollections();
    }
  }, [fetchCollections]);

  useEffect(() => {
    setHasToken(Boolean(getStoredToken()));
    setShowSaveForm(false);
    setSaveError(null);
    setEditModalOpen(false);
  }, [selectedNodeId]);

  const selected = nodes.find((n) => n.id === selectedNodeId);
  const linkedPoolId =
    typeof selected?.data.pool_node_id === "string" && selected.data.pool_node_id
      ? selected.data.pool_node_id
      : null;
  const linkedPoolNode = linkedPoolId
    ? (poolItems.find((p) => p.id === linkedPoolId) ?? null)
    : null;
  const isLinked = linkedPoolId !== null;
  const affectedWorkflowNames =
    linkedPoolNode?.used_in_workflows.map((w) => w.workflow_name).filter(Boolean) ?? [];

  const currentProvider = String(selected?.data.provider || "deepseek");
  const currentModel = String(selected?.data.model || "deepseek-chat");
  const presetModels = PROVIDER_MODELS[currentProvider] ?? [];
  const isCustomModel =
    presetModels.length === 0 || !presetModels.some((m) => m.id === currentModel);

  const lockedInputClass = isLinked
    ? "cursor-not-allowed border-slate-800 bg-slate-900/50 text-slate-400 opacity-75"
    : "border-slate-700 bg-slate-900 text-slate-100 focus:border-sky-500";

  const selectedCollectionIds = Array.isArray(selected?.data.rag_collection_ids)
    ? selected.data.rag_collection_ids.filter((id): id is string => typeof id === "string")
    : [];

  function toggleCollectionId(collectionId: string) {
    if (!selected || isLinked) return;
    const nextIds = selectedCollectionIds.includes(collectionId)
      ? selectedCollectionIds.filter((id) => id !== collectionId)
      : [...selectedCollectionIds, collectionId];
    updateNodeData(selected.id, { rag_collection_ids: nextIds });
  }

  function renderAuthorizedCollectionsSection() {
    return (
      <div className="mt-3 space-y-2 border-t border-slate-800/80 pt-2.5">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-medium text-slate-300">Authorized Collections</span>
          <Link
            href="/knowledge"
            className="text-[10px] font-medium text-sky-400 hover:text-sky-300"
          >
            Manage Knowledge Base →
          </Link>
        </div>

        {collections.length === 0 ? (
          <div className="rounded border border-dashed border-slate-700 bg-slate-950/60 px-2.5 py-2 text-[11px] text-slate-400">
            No collections yet.{" "}
            <Link href="/knowledge" className="text-sky-400 underline hover:text-sky-300">
              Create one
            </Link>{" "}
            to scope document access.
          </div>
        ) : (
          <div className="max-h-40 space-y-1 overflow-y-auto pr-1">
            {collections.map((col) => {
              const checked = selectedCollectionIds.includes(col.id);
              const dotClass = getCollectionColorMeta(col.color).dot;
              return (
                <label
                  key={col.id}
                  className={`flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/70 px-2 py-1.5 text-[11px] ${
                    isLinked
                      ? "cursor-not-allowed opacity-70"
                      : "cursor-pointer hover:border-slate-700"
                  }`}
                >
                  <span className="flex min-w-0 items-center gap-2 text-slate-200">
                    <input
                      type="checkbox"
                      disabled={isLinked}
                      checked={checked}
                      onChange={() => toggleCollectionId(col.id)}
                      className="h-3.5 w-3.5 shrink-0 accent-sky-500 disabled:cursor-not-allowed"
                    />
                    <span className={`h-2 w-2 shrink-0 rounded-full ${dotClass}`} />
                    <span className="truncate">{col.name}</span>
                  </span>
                  <span className="shrink-0 rounded-full bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                    {col.document_count}
                  </span>
                </label>
              );
            })}
          </div>
        )}

        <p className="text-[10px] leading-relaxed text-slate-500">
          None selected = searches all workspace documents; select collections to restrict this
          agent&apos;s access.
        </p>
      </div>
    );
  }

  function openSaveForm() {
    if (!selected) return;
    setHasToken(Boolean(getStoredToken()));
    setSaveName(String(selected.data.label || ""));
    setSaveDescription(
      typeof selected.data.description === "string" ? selected.data.description : "",
    );
    setSaveTags("");
    setSaveError(null);
    setShowSaveForm(true);
  }

  async function handleSaveToPool(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!selected || !selected.type || !isPoolNodeType(selected.type)) return;

    const trimmedName = saveName.trim();
    if (!trimmedName) {
      setSaveError("Pool node name is required.");
      return;
    }

    const parsedTags = saveTags
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);

    const { pool_node_id: _ignoredPoolId, ...restData } = selected.data;
    const config: Record<string, unknown> = { ...restData };
    if (selected.type === "supervisor") {
      delete config.managed_agent_ids;
    }

    setSavingToPool(true);
    setSaveError(null);
    try {
      const created = await createItem({
        node_type: selected.type,
        name: trimmedName,
        description: saveDescription.trim() ? saveDescription.trim() : null,
        tags: parsedTags,
        config,
      });
      linkNodeToPool(selected.id, created);
      setShowSaveForm(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to save node to pool");
    } finally {
      setSavingToPool(false);
    }
  }

  return (
    <aside className="flex h-full w-80 flex-col border-l border-slate-800 bg-slate-950/95">
      <div className="flex items-center gap-2 border-b border-slate-800 px-4 py-3">
        <SlidersHorizontal className="h-4 w-4 text-sky-400" />
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
          {selected ? `Inspector — ${selected.type}` : "Workflow Guardrails"}
        </h2>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {!selected ? (
          <div className="space-y-4">
            <p className="text-slate-400">
              Select any node on the canvas to configure its LLM provider, model, prompt, RAG, MCP
              tools, or Human-in-the-Loop policy.
            </p>
            <div>
              <label className="mb-1 block font-medium text-slate-300">
                LangGraph Recursion Limit (1–50)
              </label>
              <input
                type="number"
                min={1}
                max={50}
                value={recursionLimit}
                onChange={(e) => setRecursionLimit(Number(e.target.value))}
                className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
              />
              <p className="mt-1 text-[11px] text-slate-500">
                Enforced strictly by the backend compiler to prevent infinite agent loops.
              </p>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            {isLinked && (
              <div className="space-y-2.5 rounded-lg border border-amber-500/40 bg-amber-950/35 p-3 text-amber-200">
                <div className="flex items-start gap-2">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                  <div className="min-w-0 space-y-1">
                    <p className="font-semibold text-amber-100">
                      Shared Pool Node: {linkedPoolNode?.name ?? "Pool Node"}
                    </p>
                    <p className="text-[11px] leading-relaxed text-amber-200/90">
                      {linkedPoolNode
                        ? affectedWorkflowNames.length > 0
                          ? `Used in ${linkedPoolNode.usage_count} workflow(s): ${affectedWorkflowNames.join(", ")}. Editing updates all linked workflows.`
                          : `Used in ${linkedPoolNode.usage_count} workflow(s). Editing updates all linked workflows.`
                        : "Loading linked pool node details. Editing updates all linked workflows."}
                    </p>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={!linkedPoolNode}
                    onClick={() => setEditModalOpen(true)}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md border border-amber-400/50 bg-amber-500/20 px-2.5 py-1.5 text-[11px] font-semibold text-amber-100 transition hover:bg-amber-500/30 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <Pencil className="h-3 w-3" />
                    Edit Pool Node
                  </button>
                  <button
                    type="button"
                    onClick={() => unlinkNodeFromPool(selected.id)}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] font-medium text-slate-200 transition hover:bg-slate-800"
                  >
                    <Unlink className="h-3 w-3" />
                    Unlink (Local Copy)
                  </button>
                </div>
              </div>
            )}

            <div>
              <label className="mb-1 block font-medium text-slate-300">Node ID</label>
              <input
                type="text"
                readOnly
                value={selected.id}
                className="w-full rounded-md border border-slate-800 bg-slate-900/60 px-3 py-1.5 font-mono text-slate-400"
              />
            </div>

            <div>
              <label className="mb-1 block font-medium text-slate-300">Label</label>
              <input
                type="text"
                disabled={isLinked}
                value={selected.data.label || ""}
                onChange={(e) => updateNodeData(selected.id, { label: e.target.value })}
                className={`w-full rounded-md border px-3 py-1.5 focus:outline-none ${lockedInputClass}`}
              />
            </div>

            {(selected.type === "agent" ||
              selected.type === "supervisor" ||
              selected.type === "router") && (
              <>
                <div className="space-y-2.5">
                  <div>
                    <label className="mb-1 block font-medium text-slate-300">Provider</label>
                    <select
                      disabled={isLinked}
                      value={currentProvider}
                      onChange={(e) => {
                        const nextProvider = e.target.value;
                        const firstModel = PROVIDER_MODELS[nextProvider]?.[0]?.id ?? currentModel;
                        updateNodeData(selected.id, {
                          provider: nextProvider,
                          model: firstModel,
                        });
                      }}
                      className={`w-full rounded-md border px-2.5 py-1.5 focus:outline-none ${lockedInputClass}`}
                    >
                      {Object.keys(PROVIDER_MODELS).map((key) => (
                        <option key={key} value={key}>
                          {PROVIDER_LABELS[key] ?? key}
                        </option>
                      ))}
                      <option value="custom">{PROVIDER_LABELS.custom}</option>
                    </select>
                  </div>

                  <div>
                    <label className="mb-1 block font-medium text-slate-300">Model</label>
                    <select
                      disabled={isLinked}
                      value={isCustomModel ? "__custom__" : currentModel}
                      onChange={(e) => {
                        if (e.target.value === "__custom__") {
                          updateNodeData(selected.id, { model: "" });
                        } else {
                          updateNodeData(selected.id, { model: e.target.value });
                        }
                      }}
                      className={`w-full rounded-md border px-2.5 py-1.5 font-mono focus:outline-none ${lockedInputClass}`}
                    >
                      {presetModels.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.label}
                        </option>
                      ))}
                      <option value="__custom__">Custom model ID...</option>
                    </select>

                    {isCustomModel && (
                      <input
                        type="text"
                        disabled={isLinked}
                        placeholder="e.g. deepseek-chat"
                        value={currentModel}
                        onChange={(e) => updateNodeData(selected.id, { model: e.target.value })}
                        className={`mt-2 w-full rounded-md border px-2.5 py-1.5 font-mono focus:outline-none ${lockedInputClass}`}
                      />
                    )}
                  </div>
                </div>

                {selected.type !== "router" && (
                  <div>
                    <label className="mb-1 block font-medium text-slate-300">System Prompt</label>
                    <textarea
                      rows={5}
                      disabled={isLinked}
                      value={String(selected.data.system_prompt || "")}
                      onChange={(e) =>
                        updateNodeData(selected.id, { system_prompt: e.target.value })
                      }
                      className={`w-full rounded-md border p-2.5 focus:outline-none ${lockedInputClass}`}
                    />
                  </div>
                )}
              </>
            )}

            {selected.type === "agent" && (
              <div
                className={`rounded-lg border border-slate-800 bg-slate-900/70 p-3 ${
                  isLinked ? "opacity-75" : ""
                }`}
              >
                <label className="flex items-center justify-between font-medium text-slate-200">
                  <span>Enable pgvector RAG</span>
                  <input
                    type="checkbox"
                    disabled={isLinked}
                    checked={Boolean(selected.data.rag_enabled)}
                    onChange={(e) =>
                      updateNodeData(selected.id, { rag_enabled: e.target.checked })
                    }
                    className="h-4 w-4 accent-emerald-500 disabled:cursor-not-allowed"
                  />
                </label>
                {selected.data.rag_enabled && (
                  <div className="mt-2">
                    <label className="mb-1 block text-[11px] text-slate-400">Top-K Chunks</label>
                    <input
                      type="number"
                      min={1}
                      max={20}
                      disabled={isLinked}
                      value={Number(selected.data.rag_top_k ?? 5)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        updateNodeData(selected.id, {
                          rag_top_k: Math.max(1, Math.min(20, Number.isNaN(val) ? 5 : Math.round(val))),
                        });
                      }}
                      className={`w-full rounded border px-2.5 py-1 focus:outline-none ${
                        isLinked
                          ? "cursor-not-allowed border-slate-800 bg-slate-950/60 text-slate-400"
                          : "border-slate-700 bg-slate-950 text-slate-100"
                      }`}
                    />
                    {renderAuthorizedCollectionsSection()}
                  </div>
                )}
              </div>
            )}

            {selected.type === "tool" && (
              <div className="space-y-3">
                <div>
                  <label className="mb-1 block font-medium text-slate-300">Tool Kind</label>
                  <select
                    disabled={isLinked}
                    value={String(selected.data.tool_kind || "mcp")}
                    onChange={(e) => updateNodeData(selected.id, { tool_kind: e.target.value })}
                    className={`w-full rounded-md border px-2.5 py-1.5 focus:outline-none ${lockedInputClass}`}
                  >
                    {TOOL_KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind.toUpperCase()}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block font-medium text-slate-300">Operation Name</label>
                  <input
                    type="text"
                    disabled={isLinked}
                    value={String(selected.data.operation_name || "")}
                    placeholder="e.g. cosine_search"
                    onChange={(e) =>
                      updateNodeData(selected.id, {
                        operation_name: e.target.value.trim() ? e.target.value : null,
                      })
                    }
                    className={`w-full rounded-md border px-3 py-1.5 font-mono focus:outline-none ${lockedInputClass}`}
                  />
                </div>

                {selected.data.tool_kind === "rag" && (
                  <div
                    className={`rounded-lg border border-slate-800 bg-slate-900/70 p-3 ${
                      isLinked ? "opacity-75" : ""
                    }`}
                  >
                    <div className="mb-1 text-[11px] font-medium text-slate-200">
                      RAG Search Settings
                    </div>
                    <label className="mb-1 block text-[11px] text-slate-400">Top-K Chunks</label>
                    <input
                      type="number"
                      min={1}
                      max={20}
                      disabled={isLinked}
                      value={Number(selected.data.rag_top_k ?? 5)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        updateNodeData(selected.id, {
                          rag_top_k: Math.max(1, Math.min(20, Number.isNaN(val) ? 5 : Math.round(val))),
                        });
                      }}
                      className={`w-full rounded border px-2.5 py-1 focus:outline-none ${
                        isLinked
                          ? "cursor-not-allowed border-slate-800 bg-slate-950/60 text-slate-400"
                          : "border-slate-700 bg-slate-950 text-slate-100"
                      }`}
                    />
                    {renderAuthorizedCollectionsSection()}
                  </div>
                )}
              </div>
            )}

            {selected.type === "human_approval" && (
              <div>
                <label className="mb-1 block font-medium text-slate-300">Approval Prompt</label>
                <textarea
                  rows={3}
                  disabled={isLinked}
                  value={String(selected.data.prompt_message || "")}
                  onChange={(e) =>
                    updateNodeData(selected.id, { prompt_message: e.target.value })
                  }
                  className={`w-full rounded-md border p-2.5 focus:outline-none ${lockedInputClass}`}
                />
              </div>
            )}

            {!linkedPoolId && selected.type && isPoolNodeType(selected.type) && (
              <div className="border-t border-slate-800 pt-4">
                {!showSaveForm ? (
                  <div className="space-y-1.5">
                    <button
                      type="button"
                      disabled={!hasToken}
                      onClick={openSaveForm}
                      className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-950/35 px-3 py-2 text-xs font-medium text-cyan-200 transition hover:bg-cyan-900/40 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <BookmarkPlus className="h-3.5 w-3.5" />
                      Save to Node Pool
                    </button>
                    {!hasToken && (
                      <p className="text-center text-[11px] text-slate-500">
                        Sign in to save to Node Pool
                      </p>
                    )}
                  </div>
                ) : (
                  <form
                    onSubmit={(e) => void handleSaveToPool(e)}
                    className="space-y-2.5 rounded-lg border border-cyan-500/30 bg-slate-900/80 p-3"
                  >
                    <p className="font-semibold text-cyan-200">Save to Node Pool</p>
                    {saveError && (
                      <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2.5 py-1.5 text-[11px] text-rose-300">
                        {saveError}
                      </div>
                    )}
                    <div>
                      <label className="mb-1 block font-medium text-slate-300">Name</label>
                      <input
                        type="text"
                        required
                        disabled={savingToPool}
                        value={saveName}
                        onChange={(e) => setSaveName(e.target.value)}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none disabled:opacity-60"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block font-medium text-slate-300">
                        Description (optional)
                      </label>
                      <textarea
                        rows={2}
                        disabled={savingToPool}
                        value={saveDescription}
                        onChange={(e) => setSaveDescription(e.target.value)}
                        placeholder="When should teams reuse this node?"
                        className="w-full rounded border border-slate-700 bg-slate-950 p-2 text-slate-100 focus:border-cyan-500 focus:outline-none disabled:opacity-60"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block font-medium text-slate-300">
                        Tags (comma-separated)
                      </label>
                      <input
                        type="text"
                        disabled={savingToPool}
                        value={saveTags}
                        onChange={(e) => setSaveTags(e.target.value)}
                        placeholder="e.g. rag, triage, support"
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100 focus:border-cyan-500 focus:outline-none disabled:opacity-60"
                      />
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <button
                        type="submit"
                        disabled={savingToPool}
                        className="flex-1 rounded bg-cyan-600 px-3 py-1.5 font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
                      >
                        {savingToPool ? "Saving..." : "Save"}
                      </button>
                      <button
                        type="button"
                        disabled={savingToPool}
                        onClick={() => {
                          setShowSaveForm(false);
                          setSaveError(null);
                        }}
                        className="rounded border border-slate-700 bg-slate-900 px-3 py-1.5 font-medium text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                )}
              </div>
            )}

            <div className="border-t border-slate-800 pt-4">
              <button
                type="button"
                onClick={() => deleteNode(selected.id)}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs font-medium text-rose-300 transition hover:bg-rose-900/50"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Delete Node
              </button>
              <p className="mt-1.5 text-center text-[11px] text-slate-500">
                Or press Delete / Backspace while selected
              </p>
            </div>
          </div>
        )}
      </div>

      {editModalOpen && linkedPoolNode && (
        <PoolNodeModal
          mode="edit"
          poolNode={linkedPoolNode}
          onClose={() => setEditModalOpen(false)}
        />
      )}
    </aside>
  );
}
