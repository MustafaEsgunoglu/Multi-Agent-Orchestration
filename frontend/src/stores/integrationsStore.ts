"use client";

import { create } from "zustand";

import {
  type ApiKeyRecord,
  createApiKey,
  createMcpServer,
  deleteApiKey,
  deleteMcpServer,
  type DiscoveredToolRecord,
  listApiKeys,
  listMcpServers,
  listMcpServerTools,
  type McpServerRecord,
  updateMcpServer,
} from "@/lib/api";

interface IntegrationsStoreState {
  apiKeys: ApiKeyRecord[];
  mcpServers: McpServerRecord[];
  toolsByServerId: Record<string, DiscoveredToolRecord[]>;
  loadingKeys: boolean;
  loadingServers: boolean;
  discoveringServerId: string | null;
  error: string | null;

  fetchApiKeys: () => Promise<void>;
  addApiKey: (payload: {
    name: string;
    provider: string;
    api_key: string;
  }) => Promise<ApiKeyRecord>;
  removeApiKey: (id: string) => Promise<void>;
  fetchMcpServers: () => Promise<void>;
  addMcpServer: (payload: {
    name: string;
    transport: "sse" | "stdio";
    endpoint_or_command: string;
    auth_headers?: Record<string, string> | null;
  }) => Promise<McpServerRecord>;
  patchMcpServer: (
    id: string,
    payload: {
      name?: string;
      transport?: "sse" | "stdio";
      endpoint_or_command?: string;
      auth_headers?: Record<string, string> | null;
      clear_auth_headers?: boolean;
      is_active?: boolean;
    },
  ) => Promise<McpServerRecord>;
  removeMcpServer: (id: string) => Promise<void>;
  discoverServerTools: (serverId: string) => Promise<DiscoveredToolRecord[]>;
}

export const useIntegrationsStore = create<IntegrationsStoreState>((set) => ({
  apiKeys: [],
  mcpServers: [],
  toolsByServerId: {},
  loadingKeys: false,
  loadingServers: false,
  discoveringServerId: null,
  error: null,

  fetchApiKeys: async () => {
    set({ loadingKeys: true, error: null });
    try {
      const apiKeys = await listApiKeys();
      set({ apiKeys, loadingKeys: false });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load API keys";
      set({ error: message, loadingKeys: false });
    }
  },

  addApiKey: async (payload) => {
    set({ error: null });
    try {
      const created = await createApiKey(payload);
      set((state) => ({
        apiKeys: [created, ...state.apiKeys.filter((k) => k.id !== created.id)],
      }));
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create API key";
      set({ error: message });
      throw err;
    }
  },

  removeApiKey: async (id) => {
    set({ error: null });
    try {
      await deleteApiKey(id);
      set((state) => ({
        apiKeys: state.apiKeys.filter((k) => k.id !== id),
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete API key";
      set({ error: message });
      throw err;
    }
  },

  fetchMcpServers: async () => {
    set({ loadingServers: true, error: null });
    try {
      const mcpServers = await listMcpServers();
      set({ mcpServers, loadingServers: false });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load MCP servers";
      set({ error: message, loadingServers: false });
    }
  },

  addMcpServer: async (payload) => {
    set({ error: null });
    try {
      const created = await createMcpServer(payload);
      set((state) => ({
        mcpServers: [created, ...state.mcpServers.filter((s) => s.id !== created.id)],
      }));
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create MCP server";
      set({ error: message });
      throw err;
    }
  },

  patchMcpServer: async (id, payload) => {
    set({ error: null });
    try {
      const updated = await updateMcpServer(id, payload);
      set((state) => ({
        mcpServers: state.mcpServers.map((s) => (s.id === id ? updated : s)),
      }));
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to update MCP server";
      set({ error: message });
      throw err;
    }
  },

  removeMcpServer: async (id) => {
    set({ error: null });
    try {
      await deleteMcpServer(id);
      set((state) => {
        const nextTools = { ...state.toolsByServerId };
        delete nextTools[id];
        return {
          mcpServers: state.mcpServers.filter((s) => s.id !== id),
          toolsByServerId: nextTools,
        };
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete MCP server";
      set({ error: message });
      throw err;
    }
  },

  discoverServerTools: async (serverId) => {
    set({ discoveringServerId: serverId, error: null });
    try {
      const result = await listMcpServerTools(serverId);
      set((state) => ({
        toolsByServerId: {
          ...state.toolsByServerId,
          [serverId]: result.tools,
        },
      }));
      return result.tools;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to discover MCP server tools";
      set({ error: message });
      throw err;
    } finally {
      set((state) => ({
        discoveringServerId:
          state.discoveringServerId === serverId ? null : state.discoveringServerId,
      }));
    }
  },
}));
