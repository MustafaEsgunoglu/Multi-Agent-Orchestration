import type { ComponentType } from "react";
import {
  Bot,
  Crown,
  Flag,
  GitBranch,
  Play,
  ShieldCheck,
  Wrench,
} from "lucide-react";

import { type PoolNodeType } from "@/lib/api";
import { WorkflowNodeType } from "@/schemas/workflow";

export const DND_NODE_MIME = "application/x-orchestrator-node-type";
export const DND_POOL_NODE_MIME = "application/x-workflow-pool-node";

export const REUSABLE_NODE_TYPES: readonly PoolNodeType[] = [
  "supervisor",
  "agent",
  "tool",
  "router",
  "human_approval",
];

export interface NodeMetaItem {
  title: string;
  label: string;
  description: string;
  accent: string;
  border: string;
  icon: ComponentType<{ className?: string }>;
  group: "agents" | "flow";
}

export const NODE_META: Record<WorkflowNodeType, NodeMetaItem> = {
  start: {
    title: "START",
    label: "Start",
    description: "Entry point that receives workflow input.",
    accent: "text-emerald-400",
    border: "border-emerald-500/50",
    icon: Play,
    group: "flow",
  },
  end: {
    title: "END",
    label: "End",
    description: "Terminal node that maps final output.",
    accent: "text-rose-400",
    border: "border-rose-500/50",
    icon: Flag,
    group: "flow",
  },
  supervisor: {
    title: "SUPERVISOR",
    label: "Supervisor",
    description: "Coordinates and delegates tasks across specialist agents.",
    accent: "text-amber-400",
    border: "border-amber-500/50",
    icon: Crown,
    group: "agents",
  },
  agent: {
    title: "AGENT",
    label: "Agent",
    description: "LLM agent with prompts, tools, and optional RAG.",
    accent: "text-sky-400",
    border: "border-sky-500/50",
    icon: Bot,
    group: "agents",
  },
  tool: {
    title: "TOOL",
    label: "Tool",
    description: "Executes an MCP, OpenAPI, RAG, or HTTP tool.",
    accent: "text-violet-400",
    border: "border-violet-500/50",
    icon: Wrench,
    group: "agents",
  },
  router: {
    title: "ROUTER",
    label: "Router",
    description: "Branches execution via LLM or rule expression.",
    accent: "text-cyan-400",
    border: "border-cyan-500/50",
    icon: GitBranch,
    group: "agents",
  },
  human_approval: {
    title: "HUMAN GATE",
    label: "Human Gate",
    description: "Pauses the run for human approval or edits.",
    accent: "text-fuchsia-400",
    border: "border-fuchsia-500/50",
    icon: ShieldCheck,
    group: "agents",
  },
};

export const PALETTE_AGENT_TYPES: WorkflowNodeType[] = [
  "supervisor",
  "agent",
  "tool",
  "router",
  "human_approval",
];

export const PALETTE_FLOW_TYPES: WorkflowNodeType[] = ["start", "end"];

export function isWorkflowNodeType(value: string): value is WorkflowNodeType {
  return Object.prototype.hasOwnProperty.call(NODE_META, value);
}

export function isPoolNodeType(value: string): value is PoolNodeType {
  return (REUSABLE_NODE_TYPES as readonly string[]).includes(value);
}
