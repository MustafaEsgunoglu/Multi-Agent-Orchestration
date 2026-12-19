"use client";

import { AlertTriangle, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { NODE_META } from "@/components/canvas/nodeMeta";
import { PROVIDER_MODELS } from "@/components/panels/NodeInspector";
import { getStoredToken, type NodePoolRecord } from "@/lib/api";
import { useKnowledgeStore } from "@/stores/knowledgeStore";
import { useNodePoolStore } from "@/stores/nodePoolStore";
import { useWorkflowStore } from "@/stores/workflowStore";

export interface PoolNodeModalProps {
  mode: "edit" | "delete";
  poolNode: NodePoolRecord;
  onClose: () => void;
}

const PROVIDER_LABELS: Record<string, string> = {
  deepseek: "DeepSeek",
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google Gemini",
  groq: "Groq",
  mistral: "Mistral",
  openrouter: "OpenRouter",
};

const TOOL_KINDS = ["mcp", "openapi", "rag", "http"] as const;

export function PoolNodeModal({ mode, poolNode, onClose }: PoolNodeModalProps) {
  const updateItem = useNodePoolStore((s) => s.updateItem);
  const deleteItem = useNodePoolStore((s) => s.deleteItem);
  const syncLinkedNodesFromPool = useWorkflowStore((s) => s.syncLinkedNodesFromPool);
  const unlinkAllNodesForPool = useWorkflowStore((s) => s.unlinkAllNodesForPool);
  const collections = useKnowledgeStore((s) => s.collections);
  const fetchCollections = useKnowledgeStore((s) => s.fetchCollections);

  const [name, setName] = useState(poolNode.name);
  const [description, setDescription] = useState(poolNode.description ?? "");
  const [tagsText, setTagsText] = useState(poolNode.tags.join(", "));
  const [label, setLabel] = useState(
    typeof poolNode.config.label === "string" && poolNode.config.label
      ? poolNode.config.label
      : poolNode.name,
  );
  const [provider, setProvider] = useState(
    typeof poolNode.config.provider === "string" && poolNode.config.provider
      ? poolNode.config.provider
      : "deepseek",
  );
  const [model, setModel] = useState(
    typeof poolNode.config.model === "string"
      ? poolNode.config.model
      : "deepseek-chat",
  );
  const [systemPrompt, setSystemPrompt] = useState(
    typeof poolNode.config.system_prompt === "string"
      ? poolNode.config.system_prompt
      : "",
  );
  const [ragEnabled, setRagEnabled] = useState(Boolean(poolNode.config.rag_enabled));
  const [ragTopK, setRagTopK] = useState(
    typeof poolNode.config.rag_top_k === "number" ? poolNode.config.rag_top_k : 5,
  );
  const [ragCollectionIds, setRagCollectionIds] = useState<string[]>(
    Array.isArray(poolNode.config.rag_collection_ids)
      ? poolNode.config.rag_collection_ids.filter((x): x is string => typeof x === "string")
      : [],
  );
  const [toolKind, setToolKind] = useState(
    typeof poolNode.config.tool_kind === "string" && poolNode.config.tool_kind
      ? poolNode.config.tool_kind
      : "mcp",
  );
  const [operationName, setOperationName] = useState(
    typeof poolNode.config.operation_name === "string"
      ? poolNode.config.operation_name
      : "",
  );
  const [promptMessage, setPromptMessage] = useState(
    typeof poolNode.config.prompt_message === "string"
      ? poolNode.config.prompt_message
      : "",
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setName(poolNode.name);
    setDescription(poolNode.description ?? "");
    setTagsText(poolNode.tags.join(", "));
    setLabel(
      typeof poolNode.config.label === "string" && poolNode.config.label
        ? poolNode.config.label
        : poolNode.name,
    );
    setProvider(
      typeof poolNode.config.provider === "string" && poolNode.config.provider
        ? poolNode.config.provider
        : "deepseek",
    );
    setModel(
      typeof poolNode.config.model === "string"
        ? poolNode.config.model
        : "deepseek-chat",
    );
    setSystemPrompt(
      typeof poolNode.config.system_prompt === "string"
        ? poolNode.config.system_prompt
        : "",
    );
    setRagEnabled(Boolean(poolNode.config.rag_enabled));
    setRagTopK(
      typeof poolNode.config.rag_top_k === "number" ? poolNode.config.rag_top_k : 5,
    );
    setRagCollectionIds(
      Array.isArray(poolNode.config.rag_collection_ids)
        ? poolNode.config.rag_collection_ids.filter((x): x is string => typeof x === "string")
        : [],
    );
    setToolKind(
      typeof poolNode.config.tool_kind === "string" && poolNode.config.tool_kind
        ? poolNode.config.tool_kind
        : "mcp",
    );
    setOperationName(
      typeof poolNode.config.operation_name === "string"
        ? poolNode.config.operation_name
        : "",
    );
    setPromptMessage(
      typeof poolNode.config.prompt_message === "string"
        ? poolNode.config.prompt_message
        : "",
    );
    setError(null);
  }, [poolNode, mode]);

  useEffect(() => {
    if (mode === "edit" && getStoredToken()) {
      void fetchCollections();
    }
  }, [mode, fetchCollections]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !submitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, submitting]);

  const meta = NODE_META[poolNode.node_type];
  const Icon = meta.icon;
  const hasLLMConfig =
    poolNode.node_type === "agent" ||
    poolNode.node_type === "supervisor" ||
    poolNode.node_type === "router";
  const hasSystemPrompt =
    poolNode.node_type === "agent" || poolNode.node_type === "supervisor";
  const presetModels = PROVIDER_MODELS[provider] ?? [];
  const isCustomModel =
    presetModels.length === 0 || !presetModels.some((m) => m.id === model);
  const affectedNames = poolNode.used_in_workflows
    .map((w) => w.workflow_name)
    .filter(Boolean);

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("Pool node name is required.");
      return;
    }

    const parsedTags = tagsText
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);

    const nextConfig: Record<string, unknown> = {
      ...poolNode.config,
      label: label.trim() || trimmedName,
    };

    if (hasLLMConfig) {
      nextConfig.provider = provider;
      nextConfig.model =
        model.trim() || (PROVIDER_MODELS[provider]?.[0]?.id ?? "deepseek-chat");
    }
    if (hasSystemPrompt) {
      nextConfig.system_prompt = systemPrompt;
    }
    if (poolNode.node_type === "agent") {
      nextConfig.rag_enabled = ragEnabled;
      nextConfig.rag_top_k = Math.max(1, Math.min(20, Math.round(ragTopK || 5)));
      nextConfig.rag_collection_ids = ragCollectionIds;
    }
    if (poolNode.node_type === "tool") {
      nextConfig.tool_kind = toolKind;
      nextConfig.operation_name = operationName.trim() ? operationName.trim() : null;
      if (toolKind === "rag") {
        nextConfig.rag_top_k = Math.max(1, Math.min(20, Math.round(ragTopK || 5)));
        nextConfig.rag_collection_ids = ragCollectionIds;
      }
    }
    if (poolNode.node_type === "human_approval") {
      nextConfig.prompt_message =
        promptMessage.trim() ||
        "Review the agent output and approve or reject to continue.";
    }

    setSubmitting(true);
    setError(null);
    try {
      const updated = await updateItem(poolNode.id, {
        name: trimmedName,
        description: description.trim() ? description.trim() : null,
        tags: parsedTags,
        config: nextConfig,
      });
      syncLinkedNodesFromPool(updated);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update pool node");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleConfirmDelete() {
    setSubmitting(true);
    setError(null);
    try {
      await deleteItem(poolNode.id);
      unlinkAllNodesForPool(poolNode.id);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete pool node");
    } finally {
      setSubmitting(false);
    }
  }

  function toggleCollectionId(collectionId: string) {
    setRagCollectionIds((prev) =>
      prev.includes(collectionId)
        ? prev.filter((id) => id !== collectionId)
        : [...prev, collectionId],
    );
  }

  function renderAuthorizedCollections() {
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
          <div className="max-h-36 space-y-1 overflow-y-auto pr-1">
            {collections.map((col) => {
              const checked = ragCollectionIds.includes(col.id);
              const dotClass =
                col.color === "emerald"
                  ? "bg-emerald-400"
                  : col.color === "amber"
                    ? "bg-amber-400"
                    : col.color === "violet"
                      ? "bg-violet-400"
                      : col.color === "rose"
                        ? "bg-rose-400"
                        : col.color === "slate"
                          ? "bg-slate-400"
                          : "bg-sky-400";
              return (
                <label
                  key={col.id}
                  className="flex cursor-pointer items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/70 px-2 py-1.5 text-[11px] hover:border-slate-700"
                >
                  <span className="flex min-w-0 items-center gap-2 text-slate-200">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleCollectionId(col.id)}
                      className="h-3.5 w-3.5 shrink-0 accent-sky-500"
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

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      onClick={() => {
        if (!submitting) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-xl rounded-2xl border border-slate-800 bg-slate-950 shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-slate-800 bg-slate-900">
              {mode === "delete" ? (
                <Trash2 className="h-4 w-4 text-rose-400" />
              ) : (
                <Icon className={`h-4 w-4 ${meta.accent}`} />
              )}
            </span>
            <div>
              <h3 className="text-sm font-bold text-white">
                {mode === "edit" ? `Edit Pool Node — ${poolNode.name}` : `Delete Pool Node — ${poolNode.name}`}
              </h3>
              <p className="text-[11px] text-slate-400">
                Type: <span className={meta.accent}>{meta.title}</span> · v{poolNode.version}
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            aria-label="Close modal"
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200 disabled:opacity-50"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {mode === "edit" ? (
          <form onSubmit={(e) => void handleSave(e)}>
            <div className="max-h-[70vh] space-y-3.5 overflow-y-auto p-5 text-xs">
              {poolNode.usage_count > 0 && (
                <div className="rounded-lg border border-amber-500/40 bg-amber-950/40 px-3.5 py-2.5 text-amber-200">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                    <p className="leading-relaxed">
                      Shared across {poolNode.usage_count} workflow(s):{" "}
                      <span className="font-semibold text-amber-100">
                        {affectedNames.length > 0
                          ? affectedNames.join(", ")
                          : `${poolNode.usage_count} workflow(s)`}
                      </span>
                      . Saving changes will immediately update all of them.
                    </p>
                  </div>
                </div>
              )}

              {error && (
                <div className="rounded-lg border border-rose-500/40 bg-rose-950/50 px-3 py-2 text-rose-300">
                  {error}
                </div>
              )}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1 block font-medium text-slate-300">Pool Name</label>
                  <input
                    type="text"
                    required
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block font-medium text-slate-300">Canvas Label</label>
                  <input
                    type="text"
                    value={label}
                    onChange={(e) => setLabel(e.target.value)}
                    className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>
              </div>

              <div>
                <label className="mb-1 block font-medium text-slate-300">Description</label>
                <input
                  type="text"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Optional summary of what this reusable node does..."
                  className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="mb-1 block font-medium text-slate-300">
                  Tags (comma-separated)
                </label>
                <input
                  type="text"
                  value={tagsText}
                  onChange={(e) => setTagsText(e.target.value)}
                  placeholder="e.g. rag, support, research"
                  className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                />
              </div>

              {hasLLMConfig && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block font-medium text-slate-300">Provider</label>
                    <select
                      value={provider}
                      onChange={(e) => {
                        const nextProvider = e.target.value;
                        const firstModel = PROVIDER_MODELS[nextProvider]?.[0]?.id ?? model;
                        setProvider(nextProvider);
                        setModel(firstModel);
                      }}
                      className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                    >
                      {Object.keys(PROVIDER_MODELS).map((key) => (
                        <option key={key} value={key}>
                          {PROVIDER_LABELS[key] ?? key}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label className="mb-1 block font-medium text-slate-300">Model</label>
                    <select
                      value={isCustomModel ? "__custom__" : model}
                      onChange={(e) => {
                        if (e.target.value === "__custom__") {
                          setModel("");
                        } else {
                          setModel(e.target.value);
                        }
                      }}
                      className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-slate-100 focus:border-sky-500 focus:outline-none"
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
                        placeholder="e.g. deepseek-chat"
                        value={model}
                        onChange={(e) => setModel(e.target.value)}
                        className="mt-2 w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-slate-100 focus:border-sky-500 focus:outline-none"
                      />
                    )}
                  </div>
                </div>
              )}

              {hasSystemPrompt && (
                <div>
                  <label className="mb-1 block font-medium text-slate-300">System Prompt</label>
                  <textarea
                    rows={4}
                    value={systemPrompt}
                    onChange={(e) => setSystemPrompt(e.target.value)}
                    className="w-full rounded-md border border-slate-700 bg-slate-900 p-2.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>
              )}

              {poolNode.node_type === "agent" && (
                <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-3">
                  <label className="flex items-center justify-between font-medium text-slate-200">
                    <span>Enable pgvector RAG</span>
                    <input
                      type="checkbox"
                      checked={ragEnabled}
                      onChange={(e) => setRagEnabled(e.target.checked)}
                      className="h-4 w-4 accent-emerald-500"
                    />
                  </label>
                  {ragEnabled && (
                    <div className="mt-2">
                      <label className="mb-1 block text-[11px] text-slate-400">
                        Top-K Chunks (1–20)
                      </label>
                      <input
                        type="number"
                        min={1}
                        max={20}
                        value={ragTopK}
                        onChange={(e) => setRagTopK(Number(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-100 focus:border-sky-500 focus:outline-none"
                      />
                      {renderAuthorizedCollections()}
                    </div>
                  )}
                </div>
              )}

              {poolNode.node_type === "tool" && (
                <div className="space-y-3">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div>
                      <label className="mb-1 block font-medium text-slate-300">Tool Kind</label>
                      <select
                        value={toolKind}
                        onChange={(e) => setToolKind(e.target.value)}
                        className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                      >
                        {TOOL_KINDS.map((kind) => (
                          <option key={kind} value={kind}>
                            {kind.toUpperCase()}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block font-medium text-slate-300">
                        Operation Name
                      </label>
                      <input
                        type="text"
                        value={operationName}
                        onChange={(e) => setOperationName(e.target.value)}
                        placeholder="e.g. cosine_search"
                        className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 font-mono text-slate-100 focus:border-sky-500 focus:outline-none"
                      />
                    </div>
                  </div>
                  {toolKind === "rag" && (
                    <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-3">
                      <label className="mb-1 block text-[11px] text-slate-400">
                        Top-K Chunks (1–20)
                      </label>
                      <input
                        type="number"
                        min={1}
                        max={20}
                        value={ragTopK}
                        onChange={(e) => setRagTopK(Number(e.target.value))}
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-100 focus:border-sky-500 focus:outline-none"
                      />
                      {renderAuthorizedCollections()}
                    </div>
                  )}
                </div>
              )}

              {poolNode.node_type === "human_approval" && (
                <div>
                  <label className="mb-1 block font-medium text-slate-300">Approval Prompt</label>
                  <textarea
                    rows={3}
                    value={promptMessage}
                    onChange={(e) => setPromptMessage(e.target.value)}
                    className="w-full rounded-md border border-slate-700 bg-slate-900 p-2.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-slate-800 px-5 py-3.5">
              <button
                type="button"
                disabled={submitting}
                onClick={onClose}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
              >
                {submitting ? "Saving..." : "Save Pool Node"}
              </button>
            </div>
          </form>
        ) : (
          <div>
            <div className="space-y-3 p-5 text-xs">
              {error && (
                <div className="rounded-lg border border-rose-500/40 bg-rose-950/50 px-3 py-2 text-rose-300">
                  {error}
                </div>
              )}

              {poolNode.usage_count > 0 ? (
                <div className="rounded-lg border border-amber-500/40 bg-amber-950/35 p-3.5 text-amber-200">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                    <div className="space-y-2">
                      <p className="font-semibold text-amber-100">
                        This pool node is referenced by {poolNode.usage_count} workflow(s):
                      </p>
                      {affectedNames.length > 0 && (
                        <ul className="list-inside list-disc space-y-0.5 text-amber-100/90">
                          {poolNode.used_in_workflows.map((wf) => (
                            <li key={wf.workflow_id}>{wf.workflow_name}</li>
                          ))}
                        </ul>
                      )}
                      <p className="leading-relaxed text-amber-200/90">
                        Deleting it will safely unlink those workflows to local snapshot copies so
                        nothing breaks.
                      </p>
                    </div>
                  </div>
                </div>
              ) : (
                <p className="leading-relaxed text-slate-300">
                  Are you sure you want to delete{" "}
                  <span className="font-semibold text-white">&ldquo;{poolNode.name}&rdquo;</span>{" "}
                  from the node pool? It is not used in any saved workflows.
                </p>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-slate-800 px-5 py-3.5">
              <button
                type="button"
                disabled={submitting}
                onClick={onClose}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={submitting}
                onClick={() => void handleConfirmDelete()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-500 disabled:opacity-50"
              >
                <Trash2 className="h-3.5 w-3.5" />
                {submitting ? "Deleting..." : "Confirm Delete"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
