"use client";

import { ExternalLink, Plus, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { OAuthProvider, OAuthProviderPresetRecord } from "@/lib/api";
import { OAUTH_COMPLETE_CHANNEL } from "@/lib/googleCalendar";
import { useIntegrationsStore } from "@/stores/integrationsStore";

const FALLBACK_PRESETS: OAuthProviderPresetRecord[] = [
  {
    provider: "google",
    label: "Google",
    authorization_url: "https://accounts.google.com/o/oauth2/v2/auth",
    token_url: "https://oauth2.googleapis.com/token",
    default_scopes: ["openid", "email", "profile"],
    platform_configured: false,
  },
  {
    provider: "github",
    label: "GitHub",
    authorization_url: "https://github.com/login/oauth/authorize",
    token_url: "https://github.com/login/oauth/access_token",
    default_scopes: ["read:user", "repo"],
    platform_configured: false,
  },
  {
    provider: "slack",
    label: "Slack",
    authorization_url: "https://slack.com/oauth/v2/authorize",
    token_url: "https://slack.com/api/oauth.v2.access",
    default_scopes: ["chat:write", "channels:read"],
    platform_configured: false,
  },
  {
    provider: "notion",
    label: "Notion",
    authorization_url: "https://api.notion.com/v1/oauth/authorize",
    token_url: "https://api.notion.com/v1/oauth/token",
    default_scopes: [],
    platform_configured: false,
  },
  {
    provider: "custom",
    label: "Custom OAuth2",
    authorization_url: "",
    token_url: "",
    default_scopes: [],
    platform_configured: false,
  },
];

function getStatusMeta(status: string): { label: string; badgeClass: string } {
  switch (status) {
    case "connected":
      return {
        label: "Connected ✓",
        badgeClass: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
      };
    case "expired":
      return {
        label: "Expired",
        badgeClass: "border-amber-500/40 bg-amber-500/15 text-amber-300",
      };
    case "error":
      return {
        label: "Error",
        badgeClass: "border-rose-500/40 bg-rose-500/15 text-rose-300",
      };
    default:
      return {
        label: "Pending",
        badgeClass: "border-slate-700 bg-slate-800/80 text-slate-300",
      };
  }
}

export function InspectorOAuthSection(props: {
  selectedConnectionId: string | null;
  onSelectConnection: (id: string | null) => void;
  disabled?: boolean;
  hasToken: boolean;
  label?: string;
}) {
  const {
    selectedConnectionId,
    onSelectConnection,
    disabled = false,
    hasToken,
    label = "OAuth2 Connection",
  } = props;

  const oauthPresets = useIntegrationsStore((s) => s.oauthPresets);
  const oauthConnections = useIntegrationsStore((s) => s.oauthConnections);
  const fetchOAuthConnections = useIntegrationsStore((s) => s.fetchOAuthConnections);
  const addOAuthConnection = useIntegrationsStore((s) => s.addOAuthConnection);
  const startOAuthAuthorize = useIntegrationsStore((s) => s.startOAuthAuthorize);
  const refreshOAuthConnectionToken = useIntegrationsStore(
    (s) => s.refreshOAuthConnectionToken,
  );

  const presets = oauthPresets.length > 0 ? oauthPresets : FALLBACK_PRESETS;
  const isDisabled = disabled || !hasToken;

  const selectedConnection = useMemo(
    () => oauthConnections.find((c) => c.id === selectedConnectionId) ?? null,
    [oauthConnections, selectedConnectionId],
  );

  const [showForm, setShowForm] = useState(false);
  const [provider, setProvider] = useState<OAuthProvider>("google");
  const [name, setName] = useState("");
  const [authorizationUrl, setAuthorizationUrl] = useState("");
  const [tokenUrl, setTokenUrl] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [scopesText, setScopesText] = useState(() =>
    (presets.find((p) => p.provider === "google")?.default_scopes ?? []).join(" "),
  );
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const [authorizing, setAuthorizing] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [pendingConnectionId, setPendingConnectionId] = useState<string | null>(null);
  const popupRef = useRef<Window | null>(null);

  useEffect(() => {
    if (!pendingConnectionId) return;
    let cancelled = false;
    const check = async () => {
      await fetchOAuthConnections();
      if (cancelled) return;
      const conn = useIntegrationsStore
        .getState()
        .oauthConnections.find((c) => c.id === pendingConnectionId);
      if (!conn) return;
      if (conn.status === "connected") {
        popupRef.current = null;
        setPendingConnectionId(null);
      } else if (conn.status === "error") {
        setActionError(conn.last_error || "OAuth2 authorization failed.");
        popupRef.current = null;
        setPendingConnectionId(null);
      }
    };
    const onEvent = () => void check();
    const channel = new BroadcastChannel(OAUTH_COMPLETE_CHANNEL);
    channel.onmessage = onEvent;
    window.addEventListener("focus", onEvent);
    const timer = window.setInterval(() => {
      if (popupRef.current && popupRef.current.closed) {
        popupRef.current = null;
        void check().finally(() => {
          if (!cancelled) setPendingConnectionId(null);
        });
      }
    }, 500);
    return () => {
      cancelled = true;
      channel.close();
      window.removeEventListener("focus", onEvent);
      window.clearInterval(timer);
    };
  }, [pendingConnectionId, fetchOAuthConnections]);

  function getPreset(p: OAuthProvider): OAuthProviderPresetRecord | undefined {
    return presets.find((item) => item.provider === p);
  }

  function resetForm(nextProvider: OAuthProvider = "google") {
    const preset = getPreset(nextProvider);
    setProvider(nextProvider);
    setName("");
    setAuthorizationUrl("");
    setTokenUrl("");
    setClientId("");
    setClientSecret("");
    setScopesText((preset?.default_scopes ?? []).join(" "));
    setFormError(null);
  }

  function handleToggleForm() {
    if (showForm) {
      resetForm("google");
      setShowForm(false);
    } else {
      resetForm("google");
      setShowForm(true);
    }
  }

  function handleProviderChange(nextProvider: OAuthProvider) {
    const preset = getPreset(nextProvider);
    setProvider(nextProvider);
    setScopesText((preset?.default_scopes ?? []).join(" "));
    if (nextProvider !== "custom") {
      setAuthorizationUrl("");
      setTokenUrl("");
    }
    setFormError(null);
  }

  async function handleQuickAdd() {
    const trimmedName = name.trim();
    if (!trimmedName) {
      setFormError("Connection name is required.");
      return;
    }

    if (provider === "custom") {
      if (!authorizationUrl.trim() || !tokenUrl.trim()) {
        setFormError("Authorization URL and Token URL are required for custom OAuth2.");
        return;
      }
    }

    const parsedScopes = scopesText
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);

    const trimmedClientId = clientId.trim();
    const trimmedClientSecret = clientSecret.trim();

    // Clear secret from component state immediately on submit.
    setClientSecret("");
    setSubmitting(true);
    setFormError(null);
    setActionError(null);

    try {
      const created = await addOAuthConnection({
        name: trimmedName,
        provider,
        ...(provider === "custom"
          ? {
              authorization_url: authorizationUrl.trim(),
              token_url: tokenUrl.trim(),
            }
          : {}),
        scopes: parsedScopes,
        ...(trimmedClientId ? { client_id: trimmedClientId } : {}),
        ...(trimmedClientSecret ? { client_secret: trimmedClientSecret } : {}),
      });
      resetForm("google");
      setShowForm(false);
      onSelectConnection(created.id);
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : "Failed to create OAuth2 connection",
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleAuthorize() {
    if (!selectedConnection || isDisabled) return;
    // Open synchronously inside the click handler so browsers don't block the popup.
    const popup = window.open("about:blank", "oauth_authorize", "width=560,height=720");
    popupRef.current = popup;
    setAuthorizing(true);
    setActionError(null);
    try {
      const returnTo = `${window.location.origin}/oauth/complete`;
      const result = await startOAuthAuthorize(selectedConnection.id, returnTo);
      setPendingConnectionId(selectedConnection.id);
      if (popup && !popup.closed) {
        popup.location.href = result.authorize_url;
      } else {
        const fallback = window.open(
          result.authorize_url,
          "oauth_authorize",
          "width=560,height=720",
        );
        popupRef.current = fallback;
      }
    } catch (err) {
      if (popup && !popup.closed) {
        popup.close();
      }
      popupRef.current = null;
      setPendingConnectionId(null);
      setActionError(
        err instanceof Error ? err.message : "Failed to start OAuth2 authorization",
      );
    } finally {
      setAuthorizing(false);
    }
  }

  async function handleRefresh() {
    if (!selectedConnection || isDisabled) return;
    setRefreshing(true);
    setActionError(null);
    try {
      await refreshOAuthConnectionToken(selectedConnection.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to refresh OAuth2 token");
    } finally {
      setRefreshing(false);
    }
  }

  const statusMeta = selectedConnection ? getStatusMeta(selectedConnection.status) : null;

  return (
    <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-900/70 p-3">
      <div className="flex items-center justify-between gap-2">
        <label className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
          <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
          <span>{label}</span>
        </label>
        <button
          type="button"
          disabled={isDisabled}
          onClick={handleToggleForm}
          className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-950/40 px-2 py-0.5 text-[10px] font-medium text-emerald-300 transition hover:bg-emerald-900/50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {showForm ? (
            <>
              <X className="h-2.5 w-2.5" />
              Cancel
            </>
          ) : (
            <>
              <Plus className="h-2.5 w-2.5" />
              Quick Add OAuth2
            </>
          )}
        </button>
      </div>

      <select
        disabled={disabled}
        value={selectedConnectionId ?? ""}
        onChange={(e) => {
          setActionError(null);
          onSelectConnection(e.target.value ? e.target.value : null);
        }}
        className={`w-full rounded-md border px-2.5 py-1.5 text-xs focus:outline-none ${
          disabled
            ? "cursor-not-allowed border-slate-800 bg-slate-900/50 text-slate-400 opacity-75"
            : "border-slate-700 bg-slate-950 text-slate-100 focus:border-emerald-500"
        }`}
      >
        <option value="">None (use API key or no OAuth2)</option>
        {oauthConnections.map((conn) => {
          const meta = getStatusMeta(conn.status);
          return (
            <option key={conn.id} value={conn.id}>
              {conn.name} [{conn.provider}] • {meta.label}
            </option>
          );
        })}
      </select>

      {selectedConnection && statusMeta && (
        <div className="space-y-2 rounded-md border border-slate-800 bg-slate-950/70 p-2">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex items-center gap-1.5">
              <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-300">
                {selectedConnection.provider}
              </span>
              <span
                className={`rounded-full border px-1.5 py-0.5 text-[9px] font-medium ${statusMeta.badgeClass}`}
              >
                {statusMeta.label}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={isDisabled || authorizing}
              onClick={() => void handleAuthorize()}
              className="inline-flex flex-1 items-center justify-center gap-1 rounded border border-sky-500/40 bg-sky-950/40 px-2 py-1 text-[10px] font-medium text-sky-300 transition hover:bg-sky-900/50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <ExternalLink className="h-2.5 w-2.5" />
              {authorizing
                ? "Opening..."
                : selectedConnection.status === "connected"
                  ? "Reconnect"
                  : "Connect"}
            </button>

            {selectedConnection.has_refresh_token && (
              <button
                type="button"
                disabled={isDisabled || refreshing}
                onClick={() => void handleRefresh()}
                className="inline-flex items-center justify-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-200 transition hover:border-emerald-500/50 hover:text-emerald-200 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <RefreshCw className={`h-2.5 w-2.5 ${refreshing ? "animate-spin" : ""}`} />
                {refreshing ? "Refreshing..." : "Refresh"}
              </button>
            )}
          </div>

          {selectedConnection.last_error && (
            <div className="rounded border border-rose-500/30 bg-rose-950/40 px-2 py-1 text-[10px] text-rose-300">
              {selectedConnection.last_error}
            </div>
          )}

          {actionError && (
            <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
              {actionError}
            </div>
          )}
        </div>
      )}

      {!hasToken && (
        <p className="text-[10px] text-slate-500">
          Sign in to manage &amp; connect OAuth2 integrations.
        </p>
      )}

      {showForm && (
        <div
          className="space-y-2 rounded-md border border-emerald-500/30 bg-slate-950/80 p-2.5"
        >
          {formError && (
            <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
              {formError}
            </div>
          )}

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Provider Preset
            </label>
            <select
              disabled={submitting}
              value={provider}
              onChange={(e) => handleProviderChange(e.target.value as OAuthProvider)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            >
              {presets.map((preset) => (
                <option key={preset.provider} value={preset.provider}>
                  {preset.label}
                  {preset.platform_configured ? " (Platform Ready)" : ""}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">Name</label>
            <input
              type="text"
              required
              disabled={submitting}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Prod Google Workspace"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          {provider === "custom" && (
            <>
              <div>
                <label className="mb-1 block text-[10px] font-medium text-slate-400">
                  Authorization URL
                </label>
                <input
                  type="url"
                  required
                  disabled={submitting}
                  value={authorizationUrl}
                  onChange={(e) => setAuthorizationUrl(e.target.value)}
                  placeholder="https://provider.example.com/oauth/authorize"
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
                />
              </div>

              <div>
                <label className="mb-1 block text-[10px] font-medium text-slate-400">
                  Token URL
                </label>
                <input
                  type="url"
                  required
                  disabled={submitting}
                  value={tokenUrl}
                  onChange={(e) => setTokenUrl(e.target.value)}
                  placeholder="https://provider.example.com/oauth/token"
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
                />
              </div>
            </>
          )}

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Client ID (optional)
            </label>
            <input
              type="text"
              disabled={submitting}
              value={clientId}
              onChange={(e) => setClientId(e.target.value)}
              placeholder="Leave empty to use platform fallback"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Client Secret (optional, encrypted)
            </label>
            <input
              type="password"
              disabled={submitting}
              autoComplete="new-password"
              value={clientSecret}
              onChange={(e) => setClientSecret(e.target.value)}
              placeholder="Encrypted at rest via AES-256-GCM"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Scopes (comma or space separated)
            </label>
            <input
              type="text"
              disabled={submitting}
              value={scopesText}
              onChange={(e) => setScopesText(e.target.value)}
              placeholder="openid email profile"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div className="flex items-center gap-1.5 pt-0.5">
            <button
              type="button"
              disabled={submitting}
              onClick={() => void handleQuickAdd()}
              className="flex-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
            >
              {submitting ? "Creating..." : "Create & Select"}
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={handleToggleForm}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 transition hover:bg-slate-800 disabled:opacity-50"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
