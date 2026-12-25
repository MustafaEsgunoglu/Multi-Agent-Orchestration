"use client";

import { create } from "zustand";

import {
  type ApiKeyRecord,
  authorizeOAuthConnection,
  createApiKey,
  createMcpServer,
  createOAuthConnection,
  deleteApiKey,
  deleteMcpServer,
  deleteOAuthConnection,
  type DiscoveredToolRecord,
  listApiKeys,
  listMcpServers,
  listMcpServerTools,
  listOAuthConnections,
  listOAuthPresets,
  type McpServerRecord,
  type OAuthAuthorizeResponse,
  type OAuthConnectionRecord,
  type OAuthProvider,
  type OAuthProviderPresetRecord,
  refreshOAuthConnection,
  updateMcpServer,
  updateOAuthConnection,
} from "@/lib/api";

interface IntegrationsStoreState {
  apiKeys: ApiKeyRecord[];
  mcpServers: McpServerRecord[];
  oauthPresets: OAuthProviderPresetRecord[];
  oauthConnections: OAuthConnectionRecord[];
  toolsByServerId: Record<string, DiscoveredToolRecord[]>;
  loadingKeys: boolean;
  loadingServers: boolean;
  loadingOAuthPresets: boolean;
  loadingOAuthConnections: boolean;
  loadingOAuth: boolean;
  discoveringServerId: string | null;
  error: string | null;

  reset: () => void;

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
    oauth_connection_id?: string | null;
  }) => Promise<McpServerRecord>;
  patchMcpServer: (
    id: string,
    payload: {
      name?: string;
      transport?: "sse" | "stdio";
      endpoint_or_command?: string;
      auth_headers?: Record<string, string> | null;
      clear_auth_headers?: boolean;
      oauth_connection_id?: string | null;
      is_active?: boolean;
    },
  ) => Promise<McpServerRecord>;
  removeMcpServer: (id: string) => Promise<void>;
  discoverServerTools: (serverId: string) => Promise<DiscoveredToolRecord[]>;

  fetchOAuthPresets: () => Promise<void>;
  fetchOAuthConnections: () => Promise<void>;
  addOAuthConnection: (payload: {
    name: string;
    provider: OAuthProvider;
    authorization_url?: string | null;
    token_url?: string | null;
    scopes?: string[] | null;
    client_id?: string | null;
    client_secret?: string | null;
  }) => Promise<OAuthConnectionRecord>;
  patchOAuthConnection: (
    id: string,
    payload: {
      name?: string;
      authorization_url?: string | null;
      token_url?: string | null;
      scopes?: string[] | null;
      client_id?: string | null;
      client_secret?: string | null;
      clear_client_secret?: boolean;
    },
  ) => Promise<OAuthConnectionRecord>;
  removeOAuthConnection: (id: string) => Promise<void>;
  startOAuthAuthorize: (id: string, returnTo?: string) => Promise<OAuthAuthorizeResponse>;
  refreshOAuthConnectionToken: (id: string) => Promise<OAuthConnectionRecord>;
}

export const useIntegrationsStore = create<IntegrationsStoreState>((set) => ({
  apiKeys: [],
  mcpServers: [],
  oauthPresets: [],
  oauthConnections: [],
  toolsByServerId: {},
  loadingKeys: false,
  loadingServers: false,
  loadingOAuthPresets: false,
  loadingOAuthConnections: false,
  loadingOAuth: false,
  discoveringServerId: null,
  error: null,

  reset: () =>
    set({
      apiKeys: [],
      mcpServers: [],
      oauthPresets: [],
      oauthConnections: [],
      toolsByServerId: {},
      loadingKeys: false,
      loadingServers: false,
      loadingOAuthPresets: false,
      loadingOAuthConnections: false,
      loadingOAuth: false,
      discoveringServerId: null,
      error: null,
    }),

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

  fetchOAuthPresets: async () => {
    set((state) => ({
      loadingOAuthPresets: true,
      loadingOAuth: true || state.loadingOAuthConnections,
      error: null,
    }));
    try {
      const oauthPresets = await listOAuthPresets();
      set((state) => ({
        oauthPresets,
        loadingOAuthPresets: false,
        loadingOAuth: state.loadingOAuthConnections,
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load OAuth2 presets";
      set((state) => ({
        error: message,
        loadingOAuthPresets: false,
        loadingOAuth: state.loadingOAuthConnections,
      }));
    }
  },

  fetchOAuthConnections: async () => {
    set((state) => ({
      loadingOAuthConnections: true,
      loadingOAuth: state.loadingOAuthPresets || true,
      error: null,
    }));
    try {
      const oauthConnections = await listOAuthConnections();
      set((state) => ({
        oauthConnections,
        loadingOAuthConnections: false,
        loadingOAuth: state.loadingOAuthPresets,
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load OAuth2 connections";
      set((state) => ({
        error: message,
        loadingOAuthConnections: false,
        loadingOAuth: state.loadingOAuthPresets,
      }));
    }
  },

  addOAuthConnection: async (payload) => {
    set({ error: null });
    try {
      const created = await createOAuthConnection(payload);
      set((state) => ({
        oauthConnections: [
          created,
          ...state.oauthConnections.filter((c) => c.id !== created.id),
        ],
      }));
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create OAuth2 connection";
      set({ error: message });
      throw err;
    }
  },

  patchOAuthConnection: async (id, payload) => {
    set({ error: null });
    try {
      const updated = await updateOAuthConnection(id, payload);
      set((state) => ({
        oauthConnections: state.oauthConnections.map((c) => (c.id === id ? updated : c)),
      }));
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to update OAuth2 connection";
      set({ error: message });
      throw err;
    }
  },

  removeOAuthConnection: async (id) => {
    set({ error: null });
    try {
      await deleteOAuthConnection(id);
      set((state) => ({
        oauthConnections: state.oauthConnections.filter((c) => c.id !== id),
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete OAuth2 connection";
      set({ error: message });
      throw err;
    }
  },

  startOAuthAuthorize: async (id, returnTo) => {
    set({ error: null });
    try {
      return await authorizeOAuthConnection(id, returnTo);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to start OAuth2 authorization";
      set({ error: message });
      throw err;
    }
  },

  refreshOAuthConnectionToken: async (id) => {
    set({ error: null });
    try {
      const updated = await refreshOAuthConnection(id);
      set((state) => ({
        oauthConnections: state.oauthConnections.map((c) => (c.id === id ? updated : c)),
      }));
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to refresh OAuth2 token";
      set({ error: message });
      throw err;
    }
  },
}));
