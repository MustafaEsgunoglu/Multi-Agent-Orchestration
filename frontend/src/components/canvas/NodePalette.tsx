"use client";

import { GripVertical } from "lucide-react";

import {
  DND_NODE_MIME,
  NODE_META,
  PALETTE_AGENT_TYPES,
  PALETTE_FLOW_TYPES,
} from "@/components/canvas/nodeMeta";
import { WorkflowNodeType } from "@/schemas/workflow";
import { useWorkflowStore } from "@/stores/workflowStore";

const PALETTE_GROUPS: ReadonlyArray<{
  title: string;
  types: readonly WorkflowNodeType[];
}> = [
  { title: "Agents & Logic", types: PALETTE_AGENT_TYPES },
  { title: "Flow Control", types: PALETTE_FLOW_TYPES },
];

export function NodePalette() {
  const addNode = useWorkflowStore((s) => s.addNode);

  return (
    <aside className="flex h-full w-56 shrink-0 select-none flex-col border-r border-slate-800 bg-slate-950/95">
      <div className="border-b border-slate-800 px-3 py-3">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
          NODE PALETTE
        </h2>
        <p className="mt-0.5 text-[11px] text-slate-400">
          Drag onto canvas or click to add
        </p>
      </div>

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
    </aside>
  );
}
