"use client";

import { create } from "zustand";

import {
  createPoolNode,
  deletePoolNode,
  listNodePool,
  type NodePoolRecord,
  type PoolNodeType,
  updatePoolNode,
} from "@/lib/api";

interface NodePoolStoreState {
  items: NodePoolRecord[];
  loading: boolean;
  error: string | null;

  fetchPool: (params?: { q?: string; node_type?: PoolNodeType }) => Promise<void>;
  createItem: (payload: {
    node_type: PoolNodeType;
    name: string;
    description?: string | null;
    config: Record<string, unknown>;
    tags?: string[];
  }) => Promise<NodePoolRecord>;
  updateItem: (
    poolNodeId: string,
    payload: {
      name?: string;
      description?: string | null;
      config?: Record<string, unknown>;
      tags?: string[];
    },
  ) => Promise<NodePoolRecord>;
  deleteItem: (poolNodeId: string) => Promise<void>;
  reset: () => void;
}

export const useNodePoolStore = create<NodePoolStoreState>((set) => ({
  items: [],
  loading: false,
  error: null,

  fetchPool: async (params) => {
    set({ loading: true, error: null });
    try {
      const items = await listNodePool(params);
      set({ items, loading: false });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load node pool";
      set({ error: message, loading: false });
    }
  },

  createItem: async (payload) => {
    set({ error: null });
    try {
      const created = await createPoolNode(payload);
      set((state) => ({
        items: [created, ...state.items.filter((item) => item.id !== created.id)],
      }));
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create pool node";
      set({ error: message });
      throw err;
    }
  },

  updateItem: async (poolNodeId, payload) => {
    set({ error: null });
    try {
      const updated = await updatePoolNode(poolNodeId, payload);
      set((state) => ({
        items: state.items.map((item) => (item.id === poolNodeId ? updated : item)),
      }));
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to update pool node";
      set({ error: message });
      throw err;
    }
  },

  deleteItem: async (poolNodeId) => {
    set({ error: null });
    try {
      await deletePoolNode(poolNodeId);
      set((state) => ({
        items: state.items.filter((item) => item.id !== poolNodeId),
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete pool node";
      set({ error: message });
      throw err;
    }
  },

  reset: () => set({ items: [], loading: false, error: null }),
}));
