"use client";

import { KeyRound, Plus, X } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import { PROVIDER_LABELS } from "@/lib/uiConstants";
import { useIntegrationsStore } from "@/stores/integrationsStore";

const KEY_PROVIDER_OPTIONS = [
  "openai",
  "anthropic",
  "google",
  "groq",
  "mistral",
  "openrouter",
  "deepseek",
  "custom",
] as const;

interface InspectorKeySectionProps {
  label?: string;
  selectedKeyId: string | null;
  defaultProvider: string;
  disabled?: boolean;
  hasToken: boolean;
  onSelectKey: (id: string | null) => void;
}

export function InspectorKeySection({
  label = "API Key",
  selectedKeyId,
  defaultProvider,
  disabled = false,
  hasToken,
  onSelectKey,
}: InspectorKeySectionProps) {
  const apiKeys = useIntegrationsStore((s) => s.apiKeys);
  const addApiKey = useIntegrationsStore((s) => s.addApiKey);

  const [showForm, setShowForm] = useState(false);
  const [keyName, setKeyName] = useState("");
  const [provider, setProvider] = useState(defaultProvider || "openai");
  const [secretKey, setSecretKey] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setProvider(defaultProvider || "openai");
  }, [defaultProvider]);

  const matchingKeys = apiKeys.filter((k) => k.provider === defaultProvider);
  const otherKeys = apiKeys.filter((k) => k.provider !== defaultProvider);
  const isDisabled = disabled || !hasToken;

  function resetForm() {
    setKeyName("");
    setProvider(defaultProvider || "openai");
    setSecretKey("");
    setError(null);
  }

  function handleToggleForm() {
    if (showForm) {
      resetForm();
      setShowForm(false);
    } else {
      setProvider(defaultProvider || "openai");
      setError(null);
      setShowForm(true);
    }
  }

  async function handleQuickAdd(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmedName = keyName.trim();
    const trimmedSecret = secretKey.trim();

    if (!trimmedName) {
      setError("Key name is required.");
      return;
    }
    if (trimmedSecret.length < 8) {
      setError("Secret key must be at least 8 characters.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await addApiKey({
        name: trimmedName,
        provider,
        api_key: trimmedSecret,
      });
      setSecretKey("");
      setKeyName("");
      setShowForm(false);
      onSelectKey(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add API key");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-900/70 p-3">
      <div className="flex items-center justify-between gap-2">
        <label className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
          <KeyRound className="h-3.5 w-3.5 text-sky-400" />
          <span>{label}</span>
        </label>
        <button
          type="button"
          disabled={isDisabled}
          onClick={handleToggleForm}
          className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-950/40 px-2 py-0.5 text-[10px] font-medium text-sky-300 transition hover:bg-sky-900/50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {showForm ? (
            <>
              <X className="h-2.5 w-2.5" />
              Cancel
            </>
          ) : (
            <>
              <Plus className="h-2.5 w-2.5" />
              Quick Add Key
            </>
          )}
        </button>
      </div>

      <select
        disabled={disabled}
        value={selectedKeyId ?? ""}
        onChange={(e) => onSelectKey(e.target.value ? e.target.value : null)}
        className={`w-full rounded-md border px-2.5 py-1.5 text-xs focus:outline-none ${
          disabled
            ? "cursor-not-allowed border-slate-800 bg-slate-900/50 text-slate-400 opacity-75"
            : "border-slate-700 bg-slate-950 text-slate-100 focus:border-sky-500"
        }`}
      >
        <option value="">Workspace Default / Env Fallback</option>
        {matchingKeys.length > 0 && (
          <optgroup label={PROVIDER_LABELS[defaultProvider] ?? defaultProvider}>
            {matchingKeys.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({k.provider} • {k.key_hint})
              </option>
            ))}
          </optgroup>
        )}
        {otherKeys.length > 0 && (
          <optgroup label="Other Providers">
            {otherKeys.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({k.provider} • {k.key_hint})
              </option>
            ))}
          </optgroup>
        )}
      </select>

      {!hasToken && (
        <p className="text-[10px] text-slate-500">
          Sign in to manage &amp; attach encrypted API keys.
        </p>
      )}

      {showForm && (
        <form
          onSubmit={(e) => void handleQuickAdd(e)}
          className="space-y-2 rounded-md border border-sky-500/30 bg-slate-950/80 p-2.5"
        >
          {error && (
            <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
              {error}
            </div>
          )}

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">Name</label>
            <input
              type="text"
              required
              disabled={submitting}
              value={keyName}
              onChange={(e) => setKeyName(e.target.value)}
              placeholder="e.g. Prod OpenAI Key"
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">Provider</label>
            <select
              disabled={submitting}
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-60"
            >
              {KEY_PROVIDER_OPTIONS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_LABELS[p] ?? p}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">
              Secret Key (encrypted at rest)
            </label>
            <input
              type="password"
              required
              minLength={8}
              disabled={submitting}
              autoComplete="new-password"
              value={secretKey}
              onChange={(e) => setSecretKey(e.target.value)}
              placeholder="sk-..."
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:opacity-60"
            />
          </div>

          <div className="flex items-center gap-1.5 pt-0.5">
            <button
              type="submit"
              disabled={submitting}
              className="flex-1 rounded bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
            >
              {submitting ? "Encrypting..." : "Save & Attach"}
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
        </form>
      )}
    </div>
  );
}
