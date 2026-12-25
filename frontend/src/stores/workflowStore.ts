"use client";

import {
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
} from "@xyflow/react";
import { create } from "zustand";

import { type NodePoolRecord } from "@/lib/api";
import {
  WorkflowDefinition,
  WorkflowDefinitionSchema,
  WorkflowNodeType,
} from "@/schemas/workflow";

export type NodeRunStatus = "idle" | "running" | "completed" | "waiting_approval" | "failed";

export interface StudioNodeData extends Record<string, unknown> {
  label: string;
  description?: string | null;
  pool_node_id?: string | null;
  provider?: string;
  model?: string;
  system_prompt?: string;
  temperature?: number;
  rag_enabled?: boolean;
  rag_top_k?: number;
  tool_kind?: string;
  operation_name?: string | null;
  routing_strategy?: string;
  managed_agent_ids?: string[];
  mode?: string;
  prompt_message?: string;
  allowed_actions?: string[];
}

export const BLANK_WORKFLOW: WorkflowDefinition = {
  schema_version: "1.0",
  execution_config: {
    recursion_limit: 25,
    timeout_seconds: 300,
  },
  variables: {},
  nodes: [
    {
      id: "start_1",
      type: "start",
      position: { x: 120, y: 200 },
      data: { label: "User Trigger", input_schema: {} },
    },
    {
      id: "end_1",
      type: "end",
      position: { x: 640, y: 200 },
      data: { label: "Final Output", output_mapping: {} },
    },
  ],
  edges: [],
};

export const STARTER_WORKFLOW: WorkflowDefinition = {
  schema_version: "1.0",
  execution_config: {
    recursion_limit: 25,
    timeout_seconds: 300,
  },
  variables: {},
  nodes: [
    {
      id: "start_1",
      type: "start",
      position: { x: 60, y: 180 },
      data: { label: "User Trigger", input_schema: {} },
    },
    {
      id: "sup_1",
      type: "supervisor",
      position: { x: 320, y: 180 },
      data: {
        label: "Lead Supervisor",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.2,
        max_tokens: 2048,
        system_prompt: "Route incoming requests to the best specialist agent.",
        routing_strategy: "llm_router",
        managed_agent_ids: ["agent_rag", "agent_tool"],
      },
    },
    {
      id: "agent_rag",
      type: "agent",
      position: { x: 620, y: 70 },
      data: {
        label: "RAG Researcher",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.2,
        max_tokens: 2048,
        system_prompt: "Answer questions clearly and concisely using available context.",
        tool_ids: [],
        mcp_server_ids: [],
        openapi_tools: [],
        http_tools: [],
        rag_enabled: true,
        rag_collection_ids: [],
        rag_top_k: 5,
      },
    },
    {
      id: "agent_tool",
      type: "agent",
      position: { x: 620, y: 290 },
      data: {
        label: "MCP Action Agent",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.1,
        max_tokens: 2048,
        system_prompt: "Execute external MCP & OpenAPI tools safely.",
        tool_ids: [],
        mcp_server_ids: [],
        openapi_tools: [],
        http_tools: [],
        rag_enabled: false,
        rag_collection_ids: [],
        rag_top_k: 5,
      },
    },
    {
      id: "hitl_1",
      type: "human_approval",
      position: { x: 920, y: 180 },
      data: {
        label: "Human Approval",
        prompt_message: "Review agent output before finalizing.",
        timeout_seconds: 86400,
        allowed_actions: ["approve", "reject", "edit"],
      },
    },
    {
      id: "end_1",
      type: "end",
      position: { x: 1180, y: 180 },
      data: { label: "Final Output", output_mapping: {} },
    },
  ],
  edges: [
    { id: "e_start_sup", source: "start_1", target: "sup_1" },
    { id: "e_sup_rag", source: "sup_1", target: "agent_rag", condition: "agent_rag" },
    { id: "e_sup_tool", source: "sup_1", target: "agent_tool", condition: "agent_tool" },
    { id: "e_rag_hitl", source: "agent_rag", target: "hitl_1" },
    { id: "e_tool_hitl", source: "agent_tool", target: "hitl_1" },
    { id: "e_hitl_end", source: "hitl_1", target: "end_1", condition: "approve" },
  ],
};

export const RESEARCH_PIPELINE_WORKFLOW: WorkflowDefinition = {
  schema_version: "1.0",
  execution_config: {
    recursion_limit: 15,
    timeout_seconds: 240,
    max_cost_usd: 0.25,
  },
  variables: {},
  nodes: [
    {
      id: "start_doc",
      type: "start",
      position: { x: 80, y: 180 },
      data: { label: "PDF / Query Input", input_schema: {} },
    },
    {
      id: "rag_fetch",
      type: "tool",
      position: { x: 360, y: 180 },
      data: {
        label: "pgvector Retriever",
        tool_kind: "rag",
        operation_name: "cosine_search",
        static_params: { top_k: 6 },
        rag_collection_ids: [],
        rag_top_k: 6,
        auth_header_name: "Authorization",
        auth_scheme: "bearer",
      },
    },
    {
      id: "synth_agent",
      type: "agent",
      position: { x: 660, y: 180 },
      data: {
        label: "Synthesis Agent",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.1,
        max_tokens: 2048,
        system_prompt:
          "Synthesize retrieved document chunks into a concise JSON summary with citations.",
        tool_ids: [],
        mcp_server_ids: [],
        openapi_tools: [],
        http_tools: [],
        rag_enabled: true,
        rag_collection_ids: [],
        rag_top_k: 6,
      },
    },
    {
      id: "end_doc",
      type: "end",
      position: { x: 960, y: 180 },
      data: { label: "Structured JSON Output", output_mapping: {} },
    },
  ],
  edges: [
    { id: "e_doc_1", source: "start_doc", target: "rag_fetch" },
    { id: "e_doc_2", source: "rag_fetch", target: "synth_agent" },
    { id: "e_doc_3", source: "synth_agent", target: "end_doc" },
  ],
};

export const WORKFLOW_TEMPLATES: Record<
  string,
  { name: string; definition: WorkflowDefinition }
> = {
  starter: {
    name: "Customer Support Multi-Agent Flow",
    definition: STARTER_WORKFLOW,
  },
  "research-pipeline": {
    name: "Document Analysis & Synthesis",
    definition: RESEARCH_PIPELINE_WORKFLOW,
  },
};

function toReactFlowNodes(def: WorkflowDefinition): Node<StudioNodeData>[] {
  return def.nodes.map((n) => ({
    id: n.id,
    type: n.type,
    position: n.position,
    data: {
      ...(n.data as StudioNodeData),
      ...(n.pool_node_id ? { pool_node_id: n.pool_node_id } : {}),
    },
  }));
}

function resolveNodePosition(
  existingNodes: Node<StudioNodeData>[],
  position?: { x: number; y: number },
): { x: number; y: number } {
  if (position) {
    return { x: Math.round(position.x), y: Math.round(position.y) };
  }
  const count = existingNodes.length;
  return { x: 180 + (count % 4) * 220, y: 120 + Math.floor(count / 4) * 140 };
}

function createUniqueNodeId(type: WorkflowNodeType, existingNodes: Node<StudioNodeData>[]): string {
  const base = `${type}_${Date.now().toString(36).slice(-4)}`;
  if (!existingNodes.some((n) => n.id === base)) return base;
  let suffix = 1;
  while (existingNodes.some((n) => n.id === `${base}_${suffix}`)) {
    suffix += 1;
  }
  return `${base}_${suffix}`;
}

function mergePoolConfig(node: Node<StudioNodeData>, poolNode: NodePoolRecord): StudioNodeData {
  const merged: StudioNodeData = {
    ...node.data,
    ...(poolNode.config as Partial<StudioNodeData>),
    label: String(poolNode.config.label || poolNode.name || node.data.label),
    pool_node_id: poolNode.id,
  };
  if (node.type === "supervisor") {
    merged.managed_agent_ids = Array.isArray(node.data.managed_agent_ids)
      ? [...node.data.managed_agent_ids]
      : [];
  }
  return merged;
}

function toReactFlowEdges(def: WorkflowDefinition): Edge[] {
  return def.edges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.source_handle ?? undefined,
    targetHandle: e.target_handle ?? undefined,
    label: e.condition ?? undefined,
    animated: true,
    style: { stroke: "#475569", strokeWidth: 2 },
  }));
}

interface WorkflowStoreState {
  activeWorkflowId: string;
  workflowName: string;
  recursionLimit: number;
  timeoutSeconds: number;
  maxCostUsd: number | null;
  variables: Record<string, unknown>;
  nodes: Node<StudioNodeData>[];
  edges: Edge[];
  selectedNodeId: string | null;
  nodeStatuses: Record<string, NodeRunStatus>;
  totalTokens: number;
  totalCostUsd: number;
  isRunning: boolean;
  lastError: string | null;
  isDirty: boolean;
  lastSavedAt: string | null;

  reset: () => void;

  setWorkflowName: (name: string) => void;
  setRecursionLimit: (limit: number) => void;
  onNodesChange: (changes: NodeChange<Node<StudioNodeData>>[]) => void;
  onEdgesChange: (changes: EdgeChange[]) => void;
  onConnect: (connection: Connection) => void;
  selectNode: (nodeId: string | null) => void;
  addNode: (type: WorkflowNodeType, position?: { x: number; y: number }) => void;
  addPoolNode: (poolNode: NodePoolRecord, position?: { x: number; y: number }) => void;
  linkNodeToPool: (nodeId: string, poolNode: NodePoolRecord) => void;
  unlinkNodeFromPool: (nodeId: string) => void;
  syncLinkedNodesFromPool: (poolNode: NodePoolRecord) => void;
  unlinkAllNodesForPool: (poolNodeId: string) => void;
  deleteNode: (nodeId: string) => void;
  updateNodeData: (nodeId: string, patch: Partial<StudioNodeData>) => void;
  createNewWorkflow: () => void;
  markSaved: (savedAt?: string) => void;
  loadTemplateById: (workflowId: string) => void;
  loadSavedWorkflow: (record: { id: string; name: string; definition: WorkflowDefinition }) => void;
  loadDefinition: (def: WorkflowDefinition) => void;
  exportDefinition: () => { ok: true; definition: WorkflowDefinition } | { ok: false; error: string };
  setNodeStatus: (nodeId: string, status: NodeRunStatus) => void;
  resetRunOverlay: () => void;
  setRunSummary: (tokens: number, costUsd: number, running: boolean) => void;
}

export const LAST_WORKFLOW_STORAGE_KEY = "orchestrator_last_workflow_id";

export const useWorkflowStore = create<WorkflowStoreState>((set, get) => ({
  activeWorkflowId: "starter",
  workflowName: "Customer Support Multi-Agent Flow",
  recursionLimit: STARTER_WORKFLOW.execution_config.recursion_limit,
  timeoutSeconds: STARTER_WORKFLOW.execution_config.timeout_seconds,
  maxCostUsd: STARTER_WORKFLOW.execution_config.max_cost_usd ?? null,
  variables: { ...STARTER_WORKFLOW.variables },
  nodes: toReactFlowNodes(STARTER_WORKFLOW),
  edges: toReactFlowEdges(STARTER_WORKFLOW),
  selectedNodeId: null,
  nodeStatuses: {},
  totalTokens: 0,
  totalCostUsd: 0,
  isRunning: false,
  lastError: null,
  isDirty: false,
  lastSavedAt: null,

  reset: () => {
    if (typeof window !== "undefined") {
      window.localStorage.removeItem(LAST_WORKFLOW_STORAGE_KEY);
    }
    set({
      activeWorkflowId: "starter",
      workflowName: "Customer Support Multi-Agent Flow",
      recursionLimit: STARTER_WORKFLOW.execution_config.recursion_limit,
      timeoutSeconds: STARTER_WORKFLOW.execution_config.timeout_seconds,
      maxCostUsd: STARTER_WORKFLOW.execution_config.max_cost_usd ?? null,
      variables: { ...STARTER_WORKFLOW.variables },
      nodes: toReactFlowNodes(STARTER_WORKFLOW),
      edges: toReactFlowEdges(STARTER_WORKFLOW),
      selectedNodeId: null,
      nodeStatuses: {},
      totalTokens: 0,
      totalCostUsd: 0,
      isRunning: false,
      lastError: null,
      isDirty: false,
      lastSavedAt: null,
    });
  },

  setWorkflowName: (workflowName) => set({ workflowName, isDirty: true }),
  setRecursionLimit: (limit) =>
    set({ recursionLimit: Math.max(1, Math.min(50, Math.round(limit))), isDirty: true }),

  onNodesChange: (changes) =>
    set((state) => {
      const removedIds = new Set(
        changes.filter((c) => c.type === "remove").map((c) => c.id),
      );
      const marksDirty = changes.some(
        (c) =>
          c.type === "remove" ||
          c.type === "add" ||
          (c.type === "position" && c.dragging === false),
      );
      let nextNodes = applyNodeChanges(changes, state.nodes);
      if (removedIds.size > 0) {
        nextNodes = nextNodes.map((node) => {
          if (node.type !== "supervisor" || !Array.isArray(node.data.managed_agent_ids)) {
            return node;
          }
          const filtered = node.data.managed_agent_ids.filter((id) => !removedIds.has(id));
          if (filtered.length === node.data.managed_agent_ids.length) return node;
          return {
            ...node,
            data: {
              ...node.data,
              managed_agent_ids: filtered,
            },
          };
        });
      }
      const nextSelectedNodeId =
        state.selectedNodeId && removedIds.has(state.selectedNodeId)
          ? null
          : state.selectedNodeId;
      return {
        nodes: nextNodes,
        selectedNodeId: nextSelectedNodeId,
        isDirty: marksDirty ? true : state.isDirty,
      };
    }),

  onEdgesChange: (changes) =>
    set((state) => {
      const marksDirty = changes.some((c) => c.type === "remove" || c.type === "add");
      return {
        edges: applyEdgeChanges(changes, state.edges),
        isDirty: marksDirty ? true : state.isDirty,
      };
    }),

  onConnect: (connection) =>
    set((state) => ({
      edges: addEdge(
        {
          ...connection,
          id: `e_${connection.source.slice(0, 20)}_${connection.target.slice(0, 20)}_${Date.now().toString(36)}`,
          animated: true,
          style: { stroke: "#475569", strokeWidth: 2 },
        },
        state.edges,
      ),
      isDirty: true,
    })),

  selectNode: (selectedNodeId) => set({ selectedNodeId }),

  addNode: (type, position) => {
    const currentNodes = get().nodes;
    const id = createUniqueNodeId(type, currentNodes);
    const defaults: Record<WorkflowNodeType, StudioNodeData> = {
      start: { label: "Start", input_schema: {} },
      end: { label: "End", output_mapping: {} },
      supervisor: {
        label: "Supervisor",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.2,
        system_prompt: "Coordinate specialist agents.",
        routing_strategy: "llm_router",
        managed_agent_ids: [],
      },
      agent: {
        label: "Specialist Agent",
        provider: "deepseek",
        model: "deepseek-chat",
        temperature: 0.2,
        system_prompt: "You are a helpful specialist AI agent.",
        tool_ids: [],
        mcp_server_ids: [],
        openapi_tools: [],
        http_tools: [],
        rag_enabled: false,
        rag_collection_ids: [],
        rag_top_k: 5,
      },
      tool: {
        label: "MCP / OpenAPI Tool",
        tool_kind: "mcp",
        static_params: {},
        rag_collection_ids: [],
        rag_top_k: 5,
      },
      router: {
        label: "Router",
        mode: "llm",
        provider: "deepseek",
        model: "deepseek-chat",
        routes: [],
      },
      human_approval: {
        label: "Human Approval",
        prompt_message: "Approve or edit the agent output.",
        timeout_seconds: 86400,
        allowed_actions: ["approve", "reject", "edit"],
      },
    };

    const resolvedPosition = resolveNodePosition(currentNodes, position);
    const newNode: Node<StudioNodeData> = {
      id,
      type,
      position: resolvedPosition,
      data: defaults[type],
    };
    set((state) => ({ nodes: [...state.nodes, newNode], selectedNodeId: id, isDirty: true }));
  },

  addPoolNode: (poolNode, position) => {
    const currentNodes = get().nodes;
    const id = createUniqueNodeId(poolNode.node_type, currentNodes);
    const resolvedPosition = resolveNodePosition(currentNodes, position);
    const newNode: Node<StudioNodeData> = {
      id,
      type: poolNode.node_type,
      position: resolvedPosition,
      data: {
        ...(poolNode.config as Partial<StudioNodeData>),
        label: String(poolNode.config.label || poolNode.name),
        pool_node_id: poolNode.id,
      },
    };
    set((state) => ({ nodes: [...state.nodes, newNode], selectedNodeId: id, isDirty: true }));
  },

  linkNodeToPool: (nodeId, poolNode) =>
    set((state) => ({
      nodes: state.nodes.map((node) =>
        node.id === nodeId ? { ...node, data: mergePoolConfig(node, poolNode) } : node,
      ),
      isDirty: true,
    })),

  unlinkNodeFromPool: (nodeId) =>
    set((state) => ({
      nodes: state.nodes.map((node) =>
        node.id === nodeId ? { ...node, data: { ...node.data, pool_node_id: null } } : node,
      ),
      isDirty: true,
    })),

  syncLinkedNodesFromPool: (poolNode) =>
    set((state) => ({
      nodes: state.nodes.map((node) =>
        node.data.pool_node_id === poolNode.id
          ? { ...node, data: mergePoolConfig(node, poolNode) }
          : node,
      ),
    })),

  unlinkAllNodesForPool: (poolNodeId) =>
    set((state) => ({
      nodes: state.nodes.map((node) =>
        node.data.pool_node_id === poolNodeId
          ? { ...node, data: { ...node.data, pool_node_id: null } }
          : node,
      ),
    })),

  deleteNode: (nodeId) =>
    set((state) => ({
      nodes: state.nodes
        .filter((n) => n.id !== nodeId)
        .map((node) => {
          if (node.type !== "supervisor" || !Array.isArray(node.data.managed_agent_ids)) {
            return node;
          }
          const filtered = node.data.managed_agent_ids.filter((id) => id !== nodeId);
          if (filtered.length === node.data.managed_agent_ids.length) return node;
          return {
            ...node,
            data: {
              ...node.data,
              managed_agent_ids: filtered,
            },
          };
        }),
      edges: state.edges.filter((e) => e.source !== nodeId && e.target !== nodeId),
      selectedNodeId: state.selectedNodeId === nodeId ? null : state.selectedNodeId,
      isDirty: true,
    })),

  updateNodeData: (nodeId, patch) =>
    set((state) => ({
      nodes: state.nodes.map((node) =>
        node.id === nodeId ? { ...node, data: { ...node.data, ...patch } } : node,
      ),
      isDirty: true,
    })),

  createNewWorkflow: () => {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(LAST_WORKFLOW_STORAGE_KEY, "new");
    }
    set({
      activeWorkflowId: "new",
      workflowName: "Untitled Workflow",
      recursionLimit: BLANK_WORKFLOW.execution_config.recursion_limit,
      timeoutSeconds: BLANK_WORKFLOW.execution_config.timeout_seconds,
      maxCostUsd: BLANK_WORKFLOW.execution_config.max_cost_usd ?? null,
      variables: { ...BLANK_WORKFLOW.variables },
      nodes: toReactFlowNodes(BLANK_WORKFLOW),
      edges: [],
      selectedNodeId: null,
      nodeStatuses: {},
      totalTokens: 0,
      totalCostUsd: 0,
      isRunning: false,
      lastError: null,
      isDirty: false,
      lastSavedAt: null,
    });
  },

  markSaved: (savedAt) =>
    set({
      isDirty: false,
      lastSavedAt: savedAt ?? new Date().toISOString(),
    }),

  loadTemplateById: (workflowId) => {
    if (workflowId === "new") {
      get().createNewWorkflow();
      return;
    }
    const resolvedId = workflowId in WORKFLOW_TEMPLATES ? workflowId : "starter";
    const tpl = WORKFLOW_TEMPLATES[resolvedId]!;
    if (typeof window !== "undefined") {
      window.localStorage.setItem(LAST_WORKFLOW_STORAGE_KEY, resolvedId);
    }
    set({
      activeWorkflowId: resolvedId,
      workflowName: tpl.name,
      recursionLimit: tpl.definition.execution_config.recursion_limit,
      timeoutSeconds: tpl.definition.execution_config.timeout_seconds,
      maxCostUsd: tpl.definition.execution_config.max_cost_usd ?? null,
      variables: { ...tpl.definition.variables },
      nodes: toReactFlowNodes(tpl.definition),
      edges: toReactFlowEdges(tpl.definition),
      selectedNodeId: null,
      nodeStatuses: {},
      totalTokens: 0,
      totalCostUsd: 0,
      isRunning: false,
      lastError: null,
      isDirty: false,
      lastSavedAt: null,
    });
  },

  loadSavedWorkflow: (record) => {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(LAST_WORKFLOW_STORAGE_KEY, record.id);
    }
    set({
      activeWorkflowId: record.id,
      workflowName: record.name,
      recursionLimit: record.definition.execution_config.recursion_limit,
      timeoutSeconds: record.definition.execution_config.timeout_seconds,
      maxCostUsd: record.definition.execution_config.max_cost_usd ?? null,
      variables: { ...record.definition.variables },
      nodes: toReactFlowNodes(record.definition),
      edges: toReactFlowEdges(record.definition),
      selectedNodeId: null,
      nodeStatuses: {},
      totalTokens: 0,
      totalCostUsd: 0,
      isRunning: false,
      lastError: null,
      isDirty: false,
      lastSavedAt: null,
    });
  },

  loadDefinition: (def) =>
    set({
      recursionLimit: def.execution_config.recursion_limit,
      timeoutSeconds: def.execution_config.timeout_seconds,
      maxCostUsd: def.execution_config.max_cost_usd ?? null,
      variables: { ...def.variables },
      nodes: toReactFlowNodes(def),
      edges: toReactFlowEdges(def),
      selectedNodeId: null,
      nodeStatuses: {},
      totalTokens: 0,
      totalCostUsd: 0,
      isRunning: false,
      lastError: null,
      isDirty: true,
    }),

  exportDefinition: () => {
    const state = get();
    const candidate = {
      schema_version: "1.0" as const,
      execution_config: {
        recursion_limit: state.recursionLimit,
        timeout_seconds: state.timeoutSeconds,
        max_cost_usd: state.maxCostUsd,
      },
      variables: state.variables,
      nodes: state.nodes.map((n) => ({
        id: n.id,
        type: (n.type || "agent") as WorkflowNodeType,
        position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
        pool_node_id: typeof n.data.pool_node_id === "string" ? n.data.pool_node_id : null,
        data: n.data,
      })),
      edges: state.edges.map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        source_handle: e.sourceHandle ?? null,
        target_handle: e.targetHandle ?? null,
        condition: typeof e.label === "string" ? e.label : null,
      })),
    };

    const parsed = WorkflowDefinitionSchema.safeParse(candidate);
    if (!parsed.success) {
      return {
        ok: false,
        error: parsed.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`).join("; "),
      };
    }
    return { ok: true, definition: parsed.data };
  },

  setNodeStatus: (nodeId, status) =>
    set((state) => ({
      nodeStatuses: { ...state.nodeStatuses, [nodeId]: status },
    })),

  resetRunOverlay: () => set({ nodeStatuses: {}, totalTokens: 0, totalCostUsd: 0, lastError: null }),

  setRunSummary: (totalTokens, totalCostUsd, isRunning) =>
    set({ totalTokens, totalCostUsd, isRunning }),
}));
