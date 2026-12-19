"use client";

import { GripVertical, LogIn, Pencil, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import {
  DND_NODE_MIME,
  DND_POOL_NODE_MIME,
  isPoolNodeType,
  NODE_META,
  PALETTE_AGENT_TYPES,
  PALETTE_FLOW_TYPES,
  REUSABLE_NODE_TYPES,
} from "@/components/canvas/nodeMeta";
import { PoolNodeModal } from "@/components/panels/PoolNodeModal";
import { getStoredToken, type NodePoolRecord, type PoolNodeType } from "@/lib/api";
import { WorkflowNodeType } from "@/schemas/workflow";
import { useNodePoolStore } from "@/stores/nodePoolStore";
import { useWorkflowStore } from "@/stores/workflowStore";

const PALETTE_GROUPS: ReadonlyArray<{
  title: string;
  types: readonly WorkflowNodeType[];
}> = [
  { title: "Agents & Logic", types: PALETTE_AGENT_TYPES },
  { title: "Flow Control", types: PALETTE_FLOW_TYPES },
];

type PaletteTab = "primitives" | "pool";

export function NodePalette() {
  const addNode = useWorkflowStore((s) => s.addNode);
  const addPoolNode = useWorkflowStore((s) => s.addPoolNode);
  const items = useNodePoolStore((s) => s.items);
  const loading = useNodePoolStore((s) => s.loading);
  const poolError = useNodePoolStore((s) => s.error);
  const fetchPool = useNodePoolStore((s) => s.fetchPool);

  const [activeTab, setActiveTab] = useState<PaletteTab>("primitives");
  const [hasToken, setHasToken] = useState(false);
  const [q, setQ] = useState("");
  const [typeFilter, setTypeFilter] = useState<"" | PoolNodeType>("");
  const [modalState, setModalState] = useState<{
    mode: "edit" | "delete";
    poolNode: NodePoolRecord;
  } | null>(null);

  useEffect(() => {
    const signedIn = Boolean(getStoredToken());
    setHasToken(signedIn);
    if (signedIn) {
      void fetchPool();
    }
  }, [fetchPool]);

  const filteredPoolItems = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return items.filter((item) => {
      if (typeFilter && item.node_type !== typeFilter) return false;
      if (!needle) return true;
      const haystack = [item.name, item.description ?? "", ...item.tags]
        .join(" ")
        .toLowerCase();
      return haystack.includes(needle);
    });
  }, [items, q, typeFilter]);

  function handleSelectTab(tab: PaletteTab) {
    setActiveTab(tab);
    if (tab === "pool") {
      const signedIn = Boolean(getStoredToken());
      setHasToken(signedIn);
      if (signedIn) {
        void fetchPool();
      }
    }
  }

  return (
    <aside className="flex h-full w-60 shrink-0 select-none flex-col border-r border-slate-800 bg-slate-950/95">
      <div className="border-b border-slate-800 px-3 pt-3 pb-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
          NODE PALETTE
        </h2>
        <p className="mt-0.5 text-[11px] text-slate-400">
          Drag onto canvas or click to add
        </p>

        <div className="mt-2.5 grid grid-cols-2 gap-1 rounded-lg border border-slate-800 bg-slate-900/80 p-1">
          <button
            type="button"
            onClick={() => handleSelectTab("primitives")}
            className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors ${
              activeTab === "primitives"
                ? "bg-slate-800 text-slate-100 shadow-sm"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            Primitives
          </button>
          <button
            type="button"
            onClick={() => handleSelectTab("pool")}
            className={`inline-flex items-center justify-center gap-1 rounded-md px-2 py-1 text-[11px] font-semibold transition-colors ${
              activeTab === "pool"
                ? "bg-slate-800 text-slate-100 shadow-sm"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <span>Node Pool</span>
            {hasToken && (
              <span className="rounded-full bg-cyan-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-cyan-300">
                {items.length}
              </span>
            )}
          </button>
        </div>
      </div>

      {activeTab === "primitives" ? (
        <div className="flex-1 space-y-4 overflow-y-auto p-3">
          {PALETTE_GROUPS.map((group) => (
            <section key={group.title} aria-label={group.title}>
              <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                {group.title}
              </h3>
              <div className="space-y-2">
                {group.types.map((type) => {
                  const meta = NODE_META[type];
                  const Icon = meta.icon;

                  return (
                    <button
                      key={type}
                      type="button"
                      draggable
                      onDragStart={(e) => {
                        e.dataTransfer.setData(DND_NODE_MIME, type);
                        e.dataTransfer.effectAllowed = "move";
                      }}
                      onClick={() => addNode(type)}
                      className={`group flex w-full cursor-grab items-start justify-between gap-2 rounded-lg border bg-slate-900/70 p-2.5 text-left transition-colors hover:bg-slate-900 active:cursor-grabbing ${meta.border}`}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Icon className={`h-3.5 w-3.5 shrink-0 ${meta.accent}`} />
                          <span className="truncate text-xs font-semibold text-slate-100">
                            {meta.label}
                          </span>
                        </div>
                        <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-slate-400">
                          {meta.description}
                        </p>
                      </div>
                      <GripVertical className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600 transition-colors group-hover:text-slate-400" />
                    </button>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden">
          {!hasToken ? (
            <div className="p-3">
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-3 text-center text-xs leading-relaxed text-slate-400">
                <p>Sign in to save &amp; share reusable nodes.</p>
                <Link
                  href="/auth"
                  className="mt-3 inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-sky-500"
                >
                  <LogIn className="h-4 w-4" />
                  Sign In
                </Link>
              </div>
            </div>
          ) : (
            <>
              <div className="space-y-2 border-b border-slate-800/80 p-3">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                  <input
                    type="text"
                    value={q}
                    onChange={(e) => setQ(e.target.value)}
                    placeholder="Search pool nodes..."
                    aria-label="Search pool nodes"
                    className="w-full rounded-md border border-slate-800 bg-slate-900 py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
                  />
                </div>
                <select
                  value={typeFilter}
                  onChange={(e) => {
                    const val = e.target.value;
                    setTypeFilter(val && isPoolNodeType(val) ? val : "");
                  }}
                  aria-label="Filter pool nodes by type"
                  className="w-full rounded-md border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
                >
                  <option value="">All Types</option>
                  {REUSABLE_NODE_TYPES.map((type) => (
                    <option key={type} value={type}>
                      {NODE_META[type].label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex-1 space-y-2 overflow-y-auto p-3">
                {poolError && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-2.5 text-[11px] text-rose-300">
                    {poolError}
                  </div>
                )}

                {loading && items.length === 0 ? (
                  <p className="py-4 text-center text-xs text-slate-500">Loading pool...</p>
                ) : filteredPoolItems.length === 0 ? (
                  <p className="py-4 text-center text-xs text-slate-500">
                    {items.length === 0
                      ? "No reusable nodes saved yet."
                      : "No matching pool nodes."}
                  </p>
                ) : (
                  filteredPoolItems.map((poolNode) => {
                    const meta = NODE_META[poolNode.node_type];
                    const Icon = meta.icon;

                    return (
                      <div
                        key={poolNode.id}
                        role="button"
                        tabIndex={0}
                        draggable
                        onDragStart={(e) => {
                          e.dataTransfer.setData(DND_POOL_NODE_MIME, JSON.stringify(poolNode));
                          e.dataTransfer.effectAllowed = "move";
                        }}
                        onClick={() => addPoolNode(poolNode)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            addPoolNode(poolNode);
                          }
                        }}
                        className={`group cursor-grab rounded-lg border bg-slate-900/75 p-2.5 text-left transition-colors hover:bg-slate-900 active:cursor-grabbing ${meta.border}`}
                      >
                        <div className="flex items-start justify-between gap-1.5">
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <Icon className={`h-3.5 w-3.5 shrink-0 ${meta.accent}`} />
                              <span className="truncate text-xs font-semibold text-slate-100">
                                {poolNode.name}
                              </span>
                            </div>
                            <div className="mt-1 flex items-center gap-1.5">
                              <span className={`text-[10px] font-semibold tracking-wider ${meta.accent}`}>
                                {meta.title}
                              </span>
                              <span
                                className={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                                  poolNode.usage_count > 0
                                    ? "bg-cyan-500/15 text-cyan-300"
                                    : "bg-slate-800 text-slate-400"
                                }`}
                              >
                                {poolNode.usage_count > 0 ? `${poolNode.usage_count} WF` : "Unused"}
                              </span>
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center gap-0.5">
                            <button
                              type="button"
                              title="Edit pool node"
                              aria-label={`Edit ${poolNode.name}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setModalState({ mode: "edit", poolNode });
                              }}
                              className="rounded p-1 text-slate-400 transition-colors hover:bg-slate-800 hover:text-sky-300"
                            >
                              <Pencil className="h-3 w-3" />
                            </button>
                            <button
                              type="button"
                              title="Delete pool node"
                              aria-label={`Delete ${poolNode.name}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setModalState({ mode: "delete", poolNode });
                              }}
                              className="rounded p-1 text-slate-400 transition-colors hover:bg-slate-800 hover:text-rose-400"
                            >
                              <Trash2 className="h-3 w-3" />
                            </button>
                          </div>
                        </div>

                        {poolNode.description && (
                          <p className="mt-1.5 line-clamp-2 text-[11px] leading-snug text-slate-400">
                            {poolNode.description}
                          </p>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            </>
          )}
        </div>
      )}

      {modalState && (
        <PoolNodeModal
          mode={modalState.mode}
          poolNode={modalState.poolNode}
          onClose={() => setModalState(null)}
        />
      )}
    </aside>
  );
}
