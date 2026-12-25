"use client";

import { KeyRound, Plug, Plus, RefreshCw, X } from "lucide-react";
import { type FormEvent, useState } from "react";

import { InspectorOAuthSection } from "@/components/panels/InspectorOAuthSection";
import { useIntegrationsStore } from "@/stores/integrationsStore";

type InspectorMcpSectionProps =
  | {
      mode: "multi";
      selectedServerIds: string[];
      selectedToolIds: string[];
      onChangeServers: (ids: string[]) => void;
      onChangeTools: (names: string[]) => void;
      disabled?: boolean;
      hasToken: boolean;
    }
  | {
      mode: "single";
      selectedServerId: string | null;
      operationName: string | null;
      onChangeServer: (id: string | null) => void;
      onChangeOperation: (name: string | null) => void;
      disabled?: boolean;
      hasToken: boolean;
    };

export function InspectorMcpSection(props: InspectorMcpSectionProps) {
  const { disabled = false, hasToken } = props;

  const mcpServers = useIntegrationsStore((s) => s.mcpServers);
  const toolsByServerId = useIntegrationsStore((s) => s.toolsByServerId);
  const discoveringServerId = useIntegrationsStore((s) => s.discoveringServerId);
  const addMcpServer = useIntegrationsStore((s) => s.addMcpServer);
  const patchMcpServer = useIntegrationsStore((s) => s.patchMcpServer);
  const discoverServerTools = useIntegrationsStore((s) => s.discoverServerTools);

  const [showAddForm, setShowAddForm] = useState(false);
  const [name, setName] = useState("");
  const [transport, setTransport] = useState<"sse" | "stdio">("sse");
  const [endpointOrCommand, setEndpointOrCommand] = useState("");
  const [authHeaderName, setAuthHeaderName] = useState("Authorization");
  const [authScheme, setAuthScheme] = useState<"bearer" | "raw">("bearer");
  const [authSecret, setAuthSecret] = useState("");
  const [oauthConnectionId, setOauthConnectionId] = useState<string | null>(null);
  const [addingServer, setAddingServer] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const [editingKeyServerId, setEditingKeyServerId] = useState<string | null>(null);
  const [editHeaderName, setEditHeaderName] = useState("Authorization");
  const [editScheme, setEditScheme] = useState<"bearer" | "raw">("bearer");
  const [editSecret, setEditSecret] = useState("");
  const [savingKey, setSavingKey] = useState(false);
  const [editKeyError, setEditKeyError] = useState<string | null>(null);

  const [discoverError, setDiscoverError] = useState<string | null>(null);

  const isDisabled = disabled || !hasToken;

  const activeServerIds =
    props.mode === "multi"
      ? props.selectedServerIds
      : props.selectedServerId
        ? [props.selectedServerId]
        : [];

  function resetAddForm() {
    setName("");
    setTransport("sse");
    setEndpointOrCommand("");
    setAuthHeaderName("Authorization");
    setAuthScheme("bearer");
    setAuthSecret("");
    setOauthConnectionId(null);
    setAddError(null);
  }

  function handleToggleAddForm() {
    if (showAddForm) {
      resetAddForm();
      setShowAddForm(false);
    } else {
      setAddError(null);
      setShowAddForm(true);
    }
  }

  function openEditKey(serverId: string) {
    setEditingKeyServerId(serverId);
    setEditHeaderName("Authorization");
    setEditScheme("bearer");
    setEditSecret("");
    setEditKeyError(null);
  }

  function closeEditKey() {
    setEditingKeyServerId(null);
    setEditSecret("");
    setEditKeyError(null);
  }

  async function handleQuickConnect(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmedName = name.trim();
    const trimmedEndpoint = endpointOrCommand.trim();
    const trimmedHeader = authHeaderName.trim() || "Authorization";
    const trimmedSecret = authSecret.trim();

    if (!trimmedName || !trimmedEndpoint) {
      setAddError("Name and endpoint/command are required.");
      return;
    }

    const authHeaders =
      trimmedSecret.length > 0
        ? {
            [trimmedHeader]:
              authScheme === "bearer" ? `Bearer ${trimmedSecret}` : trimmedSecret,
          }
        : undefined;

    setAuthSecret("");
    setAddingServer(true);
    setAddError(null);
    try {
      const created = await addMcpServer({
        name: trimmedName,
        transport,
        endpoint_or_command: trimmedEndpoint,
        ...(authHeaders ? { auth_headers: authHeaders } : {}),
        ...(oauthConnectionId ? { oauth_connection_id: oauthConnectionId } : {}),
      });
      resetAddForm();
      setShowAddForm(false);
      if (props.mode === "multi") {
        if (!props.selectedServerIds.includes(created.id)) {
          props.onChangeServers([...props.selectedServerIds, created.id]);
        }
      } else {
        props.onChangeServer(created.id);
        props.onChangeOperation(null);
      }
    } catch (err) {
      setAddError(err instanceof Error ? err.message : "Failed to connect MCP server");
    } finally {
      setAddingServer(false);
    }
  }

  async function handleSaveServerKey(e: FormEvent<HTMLFormElement>, serverId: string) {
    e.preventDefault();
    const trimmedHeader = editHeaderName.trim() || "Authorization";
    const trimmedSecret = editSecret.trim();
    if (!trimmedSecret) {
      setEditKeyError("Secret value is required.");
      return;
    }

    setEditSecret("");
    setSavingKey(true);
    setEditKeyError(null);
    try {
      await patchMcpServer(serverId, {
        auth_headers: {
          [trimmedHeader]:
            editScheme === "bearer" ? `Bearer ${trimmedSecret}` : trimmedSecret,
        },
      });
      closeEditKey();
    } catch (err) {
      setEditKeyError(err instanceof Error ? err.message : "Failed to update auth key");
    } finally {
      setSavingKey(false);
    }
  }

  async function handleClearServerKey(serverId: string) {
    setSavingKey(true);
    setEditKeyError(null);
    try {
      await patchMcpServer(serverId, { clear_auth_headers: true });
      setEditSecret("");
      closeEditKey();
    } catch (err) {
      setEditKeyError(err instanceof Error ? err.message : "Failed to clear auth headers");
    } finally {
      setSavingKey(false);
    }
  }

  async function handleUpdateServerOAuth(serverId: string, nextConnectionId: string | null) {
    setSavingKey(true);
    setEditKeyError(null);
    try {
      await patchMcpServer(serverId, { oauth_connection_id: nextConnectionId });
    } catch (err) {
      setEditKeyError(
        err instanceof Error ? err.message : "Failed to update OAuth2 connection",
      );
    } finally {
      setSavingKey(false);
    }
  }

  async function handleDiscover(serverId: string) {
    setDiscoverError(null);
    try {
      await discoverServerTools(serverId);
    } catch (err) {
      setDiscoverError(err instanceof Error ? err.message : "Failed to discover tools");
    }
  }

  function toggleMultiServer(serverId: string) {
    if (props.mode !== "multi" || disabled) return;
    const next = props.selectedServerIds.includes(serverId)
      ? props.selectedServerIds.filter((id) => id !== serverId)
      : [...props.selectedServerIds, serverId];
    props.onChangeServers(next);
  }

  function toggleMultiTool(toolName: string) {
    if (props.mode !== "multi" || disabled) return;
    const next = props.selectedToolIds.includes(toolName)
      ? props.selectedToolIds.filter((t) => t !== toolName)
      : [...props.selectedToolIds, toolName];
    props.onChangeTools(next);
  }

  return (
    <div className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-900/70 p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
          <Plug className="h-3.5 w-3.5 text-emerald-400" />
          <span>MCP Servers &amp; Tools</span>
        </span>
        <div className="flex items-center gap-1">
          {props.mode === "single" && props.selectedServerId && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => {
                props.onChangeServer(null);
                props.onChangeOperation(null);
              }}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] font-medium text-slate-300 transition hover:border-rose-500/40 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Clear
            </button>
          )}
          <button
            type="button"
            disabled={isDisabled}
            onClick={handleToggleAddForm}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-950/40 px-2 py-0.5 text-[10px] font-medium text-emerald-300 transition hover:bg-emerald-900/50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {showAddForm ? (
              <>
                <X className="h-2.5 w-2.5" />
                Cancel
              </>
            ) : (
              <>
                <Plus className="h-2.5 w-2.5" />
                Quick Connect MCP
              </>
            )}
          </button>
        </div>
      </div>

      {!hasToken && (
        <p className="text-[10px] text-slate-500">
          Sign in to connect MCP servers &amp; tools.
        </p>
      )}

      {showAddForm && (
        <form
          onSubmit={(e) => void handleQuickConnect(e)}
          className="space-y-2 rounded-md border border-emerald-500/30 bg-slate-950/80 p-2.5"
        >
          {addError && (
            <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
              {addError}
            </div>
          )}

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">Name</label>
            <input
              type="text"
              required
              disabled={addingServer}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. GitHub MCP"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div className="grid grid-cols-3 gap-1.5">
            <div>
              <label className="mb-1 block text-[10px] font-medium text-slate-400">
                Transport
              </label>
              <select
                disabled={addingServer}
                value={transport}
                onChange={(e) => setTransport(e.target.value as "sse" | "stdio")}
                className="w-full rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
              >
                <option value="sse">SSE</option>
                <option value="stdio">stdio</option>
              </select>
            </div>
            <div className="col-span-2">
              <label className="mb-1 block text-[10px] font-medium text-slate-400">
                {transport === "sse" ? "Endpoint URL" : "Command"}
              </label>
              <input
                type="text"
                required
                disabled={addingServer}
                value={endpointOrCommand}
                onChange={(e) => setEndpointOrCommand(e.target.value)}
                placeholder={transport === "sse" ? "https://mcp.example.com/sse" : "npx -y ..."}
                className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
              />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-1.5">
            <div className="col-span-2">
              <label className="mb-1 block text-[10px] font-medium text-slate-400">
                Auth Header (optional)
              </label>
              <input
                type="text"
                disabled={addingServer}
                value={authHeaderName}
                onChange={(e) => setAuthHeaderName(e.target.value)}
                placeholder="Authorization"
                className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
              />
            </div>
            <div>
              <label className="mb-1 block text-[10px] font-medium text-slate-400">Scheme</label>
              <select
                disabled={addingServer}
                value={authScheme}
                onChange={(e) => setAuthScheme(e.target.value as "bearer" | "raw")}
                className="w-full rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
              >
                <option value="bearer">Bearer</option>
                <option value="raw">Raw</option>
              </select>
            </div>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Secret Key (optional, encrypted)
            </label>
            <input
              type="password"
              disabled={addingServer}
              autoComplete="new-password"
              value={authSecret}
              onChange={(e) => setAuthSecret(e.target.value)}
              placeholder="Leave empty if no auth required"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <InspectorOAuthSection
            label="OAuth2 Connection (optional)"
            selectedConnectionId={oauthConnectionId}
            disabled={isDisabled || addingServer}
            hasToken={hasToken}
            onSelectConnection={setOauthConnectionId}
          />

          <div className="flex items-center gap-1.5 pt-0.5">
            <button
              type="submit"
              disabled={addingServer}
              className="flex-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
            >
              {addingServer ? "Connecting..." : "Connect & Select"}
            </button>
            <button
              type="button"
              disabled={addingServer}
              onClick={handleToggleAddForm}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {mcpServers.length === 0 ? (
        <div className="rounded border border-dashed border-slate-700 bg-slate-950/60 px-2.5 py-2 text-[11px] text-slate-400">
          No MCP servers connected yet.
        </div>
      ) : (
        <div className="space-y-1.5">
          {mcpServers.map((server) => {
            const isSelected = activeServerIds.includes(server.id);
            const isEditingKey = editingKeyServerId === server.id;
            const discovered = toolsByServerId[server.id] ?? [];
            const isDiscovering = discoveringServerId === server.id;

            return (
              <div
                key={server.id}
                className="space-y-1.5 rounded border border-slate-800 bg-slate-950/70 p-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <label
                    className={`flex min-w-0 flex-1 items-center gap-2 text-[11px] ${
                      disabled ? "cursor-not-allowed opacity-70" : "cursor-pointer"
                    }`}
                  >
                    {props.mode === "multi" ? (
                      <input
                        type="checkbox"
                        disabled={disabled}
                        checked={isSelected}
                        onChange={() => toggleMultiServer(server.id)}
                        className="h-3.5 w-3.5 shrink-0 accent-emerald-500 disabled:cursor-not-allowed"
                      />
                    ) : (
                      <input
                        type="radio"
                        name="inspector-mcp-server"
                        disabled={disabled}
                        checked={isSelected}
                        onChange={() => {
                          if (props.selectedServerId !== server.id) {
                            props.onChangeOperation(null);
                          }
                          props.onChangeServer(server.id);
                        }}
                        className="h-3.5 w-3.5 shrink-0 accent-emerald-500 disabled:cursor-not-allowed"
                      />
                    )}
                    <span className="truncate font-medium text-slate-200">{server.name}</span>
                  </label>

                  <div className="flex shrink-0 items-center gap-1">
                    {server.oauth_connection_id ? (
                      <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 text-[9px] font-medium text-sky-300">
                        OAuth ✓
                      </span>
                    ) : (
                      <span
                        className={`rounded-full px-1.5 py-0.5 text-[9px] font-medium ${
                          server.has_auth_headers
                            ? "border border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : "border border-slate-700 bg-slate-800/80 text-slate-400"
                        }`}
                      >
                        {server.has_auth_headers ? "Key ✓" : "No auth"}
                      </span>
                    )}
                    <button
                      type="button"
                      disabled={isDisabled}
                      onClick={() => (isEditingKey ? closeEditKey() : openEditKey(server.id))}
                      className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-200 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <KeyRound className="h-2.5 w-2.5" />
                      Auth
                    </button>
                  </div>
                </div>

                {isEditingKey && (
                  <div className="space-y-2 rounded border border-sky-500/30 bg-slate-900/90 p-2">
                    <InspectorOAuthSection
                      label="OAuth2 Connection"
                      selectedConnectionId={server.oauth_connection_id ?? null}
                      disabled={isDisabled || savingKey}
                      hasToken={hasToken}
                      onSelectConnection={(id) => void handleUpdateServerOAuth(server.id, id)}
                    />

                    <form
                      onSubmit={(e) => void handleSaveServerKey(e, server.id)}
                      className="space-y-1.5 border-t border-slate-800 pt-2"
                    >
                      {editKeyError && (
                        <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
                          {editKeyError}
                        </div>
                      )}
                      <div className="grid grid-cols-3 gap-1.5">
                        <input
                          type="text"
                          disabled={savingKey}
                          value={editHeaderName}
                          onChange={(e) => setEditHeaderName(e.target.value)}
                          placeholder="Header Name"
                          className="col-span-2 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none"
                        />
                        <select
                          disabled={savingKey}
                          value={editScheme}
                          onChange={(e) => setEditScheme(e.target.value as "bearer" | "raw")}
                          className="rounded border border-slate-700 bg-slate-950 px-1 py-1 text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none"
                        >
                          <option value="bearer">Bearer</option>
                          <option value="raw">Raw</option>
                        </select>
                      </div>
                      <input
                        type="password"
                        disabled={savingKey}
                        autoComplete="new-password"
                        value={editSecret}
                        onChange={(e) => setEditSecret(e.target.value)}
                        placeholder="Secret Value"
                        className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none"
                      />
                      <div className="flex items-center gap-1.5">
                        <button
                          type="submit"
                          disabled={savingKey}
                          className="flex-1 rounded bg-sky-600 px-2 py-1 text-[10px] font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
                        >
                          {savingKey ? "Saving..." : "Save Key"}
                        </button>
                        <button
                          type="button"
                          disabled={savingKey}
                          onClick={() => void handleClearServerKey(server.id)}
                          className="rounded border border-rose-500/40 bg-rose-950/40 px-2 py-1 text-[10px] text-rose-300 transition hover:bg-rose-900/50 disabled:opacity-50"
                        >
                          Clear Auth
                        </button>
                      </div>
                    </form>
                  </div>
                )}

                {isSelected && (
                  <div className="space-y-1.5 border-t border-slate-800/80 pt-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10px] text-slate-500">
                        {server.transport.toUpperCase()}
                      </span>
                      <button
                        type="button"
                        disabled={isDisabled || isDiscovering}
                        onClick={() => void handleDiscover(server.id)}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] font-medium text-sky-300 transition hover:border-sky-500/50 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <RefreshCw
                          className={`h-2.5 w-2.5 ${isDiscovering ? "animate-spin" : ""}`}
                        />
                        {isDiscovering ? "Discovering..." : "Discover Tools"}
                      </button>
                    </div>

                    {discovered.length > 0 && (
                      <div className="space-y-1">
                        {props.mode === "multi" ? (
                          <>
                            <div className="max-h-32 space-y-1 overflow-y-auto pr-1">
                              {discovered.map((tool) => {
                                const checked = props.selectedToolIds.includes(tool.name);
                                return (
                                  <label
                                    key={tool.name}
                                    className={`flex items-center gap-1.5 rounded border border-slate-800 bg-slate-900/70 px-2 py-1 text-[10px] ${
                                      disabled
                                        ? "cursor-not-allowed opacity-70"
                                        : "cursor-pointer hover:border-slate-700"
                                    }`}
                                  >
                                    <input
                                      type="checkbox"
                                      disabled={disabled}
                                      checked={checked}
                                      onChange={() => toggleMultiTool(tool.name)}
                                      className="h-3 w-3 shrink-0 accent-emerald-500 disabled:cursor-not-allowed"
                                    />
                                    <span className="truncate font-mono text-slate-200">
                                      {tool.name}
                                    </span>
                                  </label>
                                );
                              })}
                            </div>
                            <p className="text-[10px] text-slate-500">
                              None selected = allow all discovered tools
                            </p>
                          </>
                        ) : (
                          <div className="flex flex-wrap gap-1">
                            {discovered.map((tool) => {
                              const active = props.operationName === tool.name;
                              return (
                                <button
                                  key={tool.name}
                                  type="button"
                                  disabled={disabled}
                                  onClick={() => props.onChangeOperation(tool.name)}
                                  className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition disabled:cursor-not-allowed disabled:opacity-60 ${
                                    active
                                      ? "border-emerald-500/60 bg-emerald-500/20 text-emerald-200"
                                      : "border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500"
                                  }`}
                                >
                                  {tool.name}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {discoverError && (
        <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
          {discoverError}
        </div>
      )}
    </div>
  );
}
