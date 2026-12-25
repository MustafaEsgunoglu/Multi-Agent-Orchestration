"use client";

import { Globe, Link2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { InspectorKeySection } from "@/components/panels/InspectorKeySection";
import { InspectorOAuthSection } from "@/components/panels/InspectorOAuthSection";
import { type DiscoveredToolRecord, previewOpenApiTools } from "@/lib/api";
import type { AgentHttpToolSpec, AgentOpenApiToolBinding } from "@/schemas/workflow";

const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
const AUTH_SCHEMES = ["bearer", "raw", "none"] as const;
const TOOL_NAME_REGEX = /^[a-zA-Z0-9_-]{1,64}$/;

type AuthScheme = (typeof AUTH_SCHEMES)[number];
type HttpMethod = (typeof HTTP_METHODS)[number];

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatSchema(schema: Record<string, unknown>): string {
  try {
    return JSON.stringify(schema, null, 2);
  } catch {
    return JSON.stringify({ type: "object", properties: {} }, null, 2);
  }
}

function safeStringify(value: unknown): string {
  try {
    return JSON.stringify(value);
  } catch {
    return "__unserializable__";
  }
}

function generateUniqueHttpToolName(existing: AgentHttpToolSpec[]): string {
  const taken = new Set(existing.map((tool) => tool.name));
  let idx = 1;
  while (taken.has(`http_tool_${idx}`)) {
    idx += 1;
  }
  return `http_tool_${idx}`;
}

function alignRowIds(currentIds: string[], targetLength: number, prefix: string): string[] {
  if (currentIds.length === targetLength) return currentIds;
  const next = currentIds.slice(0, targetLength);
  let idx = 0;
  while (next.length < targetLength) {
    const candidate = `${prefix}-ext-${idx++}`;
    if (!next.includes(candidate)) {
      next.push(candidate);
    }
  }
  return next;
}

export function InspectorApiToolsSection(props: {
  openapiTools: AgentOpenApiToolBinding[];
  httpTools: AgentHttpToolSpec[];
  onChangeOpenApiTools: (next: AgentOpenApiToolBinding[]) => void;
  onChangeHttpTools: (next: AgentHttpToolSpec[]) => void;
  disabled?: boolean;
  hasToken: boolean;
}) {
  const {
    openapiTools,
    httpTools,
    onChangeOpenApiTools,
    onChangeHttpTools,
    disabled = false,
    hasToken,
  } = props;

  // Stable local row IDs so per-row drafts/previews stay aligned across add/remove.
  const nextRowIdRef = useRef<number>(1);
  const [openApiRowIdsState, setOpenApiRowIdsState] = useState<string[]>(() =>
    openapiTools.map((_, idx) => `openapi-init-${idx}`),
  );
  const [httpRowIdsState, setHttpRowIdsState] = useState<string[]>(() =>
    httpTools.map((_, idx) => `http-init-${idx}`),
  );

  const openApiRowIds = alignRowIds(openApiRowIdsState, openapiTools.length, "openapi");
  const httpRowIds = alignRowIds(httpRowIdsState, httpTools.length, "http");

  useEffect(() => {
    if (openApiRowIdsState.length !== openapiTools.length) {
      setOpenApiRowIdsState((prev) => alignRowIds(prev, openapiTools.length, "openapi"));
    }
  }, [openApiRowIdsState.length, openapiTools.length]);

  useEffect(() => {
    if (httpRowIdsState.length !== httpTools.length) {
      setHttpRowIdsState((prev) => alignRowIds(prev, httpTools.length, "http"));
    }
  }, [httpRowIdsState.length, httpTools.length]);

  // OpenAPI preview cache keyed by local row ID.
  const [previewToolsById, setPreviewToolsById] = useState<
    Record<string, DiscoveredToolRecord[]>
  >({});
  const [previewLoadingById, setPreviewLoadingById] = useState<Record<string, boolean>>({});
  const [previewErrorById, setPreviewErrorById] = useState<Record<string, string | null>>({});

  // HTTP tool local draft state keyed by local row ID.
  const lastEmittedHttpRef = useRef<AgentHttpToolSpec[]>(httpTools);
  const lastHttpSigsRef = useRef<Record<string, { name: string; schema: string }>>({});

  const [nameDraftById, setNameDraftById] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    httpTools.forEach((tool, idx) => {
      const rowId = httpRowIds[idx];
      if (!rowId) return;
      initial[rowId] = tool.name;
      lastHttpSigsRef.current[rowId] = {
        name: tool.name,
        schema: safeStringify(tool.parameters_schema),
      };
    });
    return initial;
  });
  const [nameErrorById, setNameErrorById] = useState<Record<string, string | null>>({});

  const [schemaDraftById, setSchemaDraftById] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    httpTools.forEach((tool, idx) => {
      const rowId = httpRowIds[idx];
      if (!rowId) return;
      initial[rowId] = formatSchema(tool.parameters_schema);
    });
    return initial;
  });
  const [schemaErrorById, setSchemaErrorById] = useState<Record<string, string | null>>({});

  // Resync local HTTP tool drafts when external httpTools prop changes.
  useEffect(() => {
    if (httpTools === lastEmittedHttpRef.current) {
      return;
    }
    lastEmittedHttpRef.current = httpTools;

    const activeIds = new Set(httpRowIds);
    const nextNameDrafts: Record<string, string> = {};
    const nextNameErrors: Record<string, string | null> = {};
    const nextSchemaDrafts: Record<string, string> = {};
    const nextSchemaErrors: Record<string, string | null> = {};
    let namesChanged = false;
    let schemasChanged = false;

    httpTools.forEach((tool, idx) => {
      const rowId = httpRowIds[idx];
      if (!rowId) return;
      const prevSig = lastHttpSigsRef.current[rowId];
      const schemaSig = safeStringify(tool.parameters_schema);

      if (!prevSig || prevSig.name !== tool.name) {
        nextNameDrafts[rowId] = tool.name;
        nextNameErrors[rowId] = null;
        namesChanged = true;
      }
      if (!prevSig || prevSig.schema !== schemaSig) {
        nextSchemaDrafts[rowId] = formatSchema(tool.parameters_schema);
        nextSchemaErrors[rowId] = null;
        schemasChanged = true;
      }
      lastHttpSigsRef.current[rowId] = { name: tool.name, schema: schemaSig };
    });

    for (const key of Object.keys(lastHttpSigsRef.current)) {
      if (!activeIds.has(key)) {
        delete lastHttpSigsRef.current[key];
      }
    }

    if (namesChanged) {
      setNameDraftById((prev) => {
        const merged: Record<string, string> = {};
        httpRowIds.forEach((rowId, idx) => {
          const tool = httpTools[idx];
          merged[rowId] =
            nextNameDrafts[rowId] ?? prev[rowId] ?? (tool ? tool.name : "");
        });
        return merged;
      });
      setNameErrorById((prev) => {
        const merged: Record<string, string | null> = {};
        httpRowIds.forEach((rowId) => {
          const nextErr = nextNameErrors[rowId];
          merged[rowId] = nextErr !== undefined ? nextErr : (prev[rowId] ?? null);
        });
        return merged;
      });
    }

    if (schemasChanged) {
      setSchemaDraftById((prev) => {
        const merged: Record<string, string> = {};
        httpRowIds.forEach((rowId, idx) => {
          const tool = httpTools[idx];
          merged[rowId] =
            nextSchemaDrafts[rowId] ??
            prev[rowId] ??
            (tool ? formatSchema(tool.parameters_schema) : "{}");
        });
        return merged;
      });
      setSchemaErrorById((prev) => {
        const merged: Record<string, string | null> = {};
        httpRowIds.forEach((rowId) => {
          const nextErr = nextSchemaErrors[rowId];
          merged[rowId] = nextErr !== undefined ? nextErr : (prev[rowId] ?? null);
        });
        return merged;
      });
    }
  }, [httpTools, httpRowIds]);

  function emitHttpTools(next: AgentHttpToolSpec[]) {
    lastEmittedHttpRef.current = next;
    onChangeHttpTools(next);
  }

  // OpenAPI handlers
  function handleAddOpenApi() {
    if (disabled) return;
    const newId = `openapi-${nextRowIdRef.current++}`;
    setOpenApiRowIdsState([...openApiRowIds, newId]);
    onChangeOpenApiTools([
      ...openapiTools,
      {
        spec_url: "",
        auth_api_key_id: null,
        oauth_connection_id: null,
        auth_header_name: "Authorization",
        auth_scheme: "bearer",
        allowed_operations: [],
      },
    ]);
  }

  function handleRemoveOpenApi(index: number) {
    if (disabled) return;
    const removedId = openApiRowIds[index];
    setOpenApiRowIdsState(openApiRowIds.filter((_, i) => i !== index));
    if (removedId) {
      setPreviewToolsById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
      setPreviewLoadingById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
      setPreviewErrorById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
    }
    onChangeOpenApiTools(openapiTools.filter((_, i) => i !== index));
  }

  function updateOpenApi(index: number, patch: Partial<AgentOpenApiToolBinding>) {
    if (disabled) return;
    if (patch.spec_url !== undefined) {
      const rowId = openApiRowIds[index];
      if (rowId) {
        setPreviewToolsById((prev) => {
          if (!(rowId in prev)) return prev;
          const copy = { ...prev };
          delete copy[rowId];
          return copy;
        });
        setPreviewErrorById((prev) => {
          if (!(rowId in prev)) return prev;
          const copy = { ...prev };
          delete copy[rowId];
          return copy;
        });
      }
    }
    onChangeOpenApiTools(
      openapiTools.map((binding, i) => (i === index ? { ...binding, ...patch } : binding)),
    );
  }

  function toggleOpenApiOperation(index: number, opName: string) {
    if (disabled) return;
    const binding = openapiTools[index];
    if (!binding) return;
    const current = binding.allowed_operations ?? [];
    const nextOps = current.includes(opName)
      ? current.filter((name) => name !== opName)
      : [...current, opName];
    updateOpenApi(index, { allowed_operations: nextOps });
  }

  async function handlePreviewOpenApi(index: number, rowId: string) {
    const binding = openapiTools[index];
    const specUrl = binding?.spec_url.trim() ?? "";
    if (!specUrl || disabled || !hasToken) return;

    setPreviewLoadingById((prev) => ({ ...prev, [rowId]: true }));
    setPreviewErrorById((prev) => ({ ...prev, [rowId]: null }));
    try {
      const result = await previewOpenApiTools({ spec_url: specUrl });
      setPreviewToolsById((prev) => ({ ...prev, [rowId]: result.tools }));
    } catch (err) {
      setPreviewErrorById((prev) => ({
        ...prev,
        [rowId]: err instanceof Error ? err.message : "Failed to preview OpenAPI operations",
      }));
      setPreviewToolsById((prev) => ({ ...prev, [rowId]: [] }));
    } finally {
      setPreviewLoadingById((prev) => ({ ...prev, [rowId]: false }));
    }
  }

  // Custom HTTP tool handlers
  function handleAddHttpTool() {
    if (disabled) return;
    const newId = `http-${nextRowIdRef.current++}`;
    const defaultName = generateUniqueHttpToolName(httpTools);
    const defaultSchema: Record<string, unknown> = { type: "object", properties: {} };
    setHttpRowIdsState([...httpRowIds, newId]);
    lastHttpSigsRef.current[newId] = {
      name: defaultName,
      schema: safeStringify(defaultSchema),
    };
    setNameDraftById((prev) => ({ ...prev, [newId]: defaultName }));
    setNameErrorById((prev) => ({ ...prev, [newId]: null }));
    setSchemaDraftById((prev) => ({ ...prev, [newId]: formatSchema(defaultSchema) }));
    setSchemaErrorById((prev) => ({ ...prev, [newId]: null }));
    emitHttpTools([
      ...httpTools,
      {
        name: defaultName,
        description: "Custom HTTP tool",
        method: "GET",
        url: "https://",
        headers: {},
        auth_api_key_id: null,
        oauth_connection_id: null,
        auth_header_name: "Authorization",
        auth_scheme: "bearer",
        parameters_schema: defaultSchema,
      },
    ]);
  }

  function handleRemoveHttpTool(index: number) {
    if (disabled) return;
    const removedId = httpRowIds[index];
    setHttpRowIdsState(httpRowIds.filter((_, i) => i !== index));
    if (removedId) {
      delete lastHttpSigsRef.current[removedId];
      setNameDraftById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
      setNameErrorById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
      setSchemaDraftById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
      setSchemaErrorById((prev) => {
        const copy = { ...prev };
        delete copy[removedId];
        return copy;
      });
    }
    emitHttpTools(httpTools.filter((_, i) => i !== index));
  }

  function updateHttpTool(index: number, patch: Partial<AgentHttpToolSpec>) {
    if (disabled) return;
    emitHttpTools(httpTools.map((tool, i) => (i === index ? { ...tool, ...patch } : tool)));
  }

  function handleHttpNameChange(index: number, rowId: string, raw: string) {
    setNameDraftById((prev) => ({ ...prev, [rowId]: raw }));
    const trimmed = raw.trim();
    if (!TOOL_NAME_REGEX.test(trimmed)) {
      setNameErrorById((prev) => ({
        ...prev,
        [rowId]: "Name must be 1–64 chars using letters, numbers, '_' or '-'.",
      }));
      return;
    }
    setNameErrorById((prev) => ({ ...prev, [rowId]: null }));
    const currentSchemaSig =
      lastHttpSigsRef.current[rowId]?.schema ??
      safeStringify(httpTools[index]?.parameters_schema ?? {});
    lastHttpSigsRef.current[rowId] = { name: trimmed, schema: currentSchemaSig };
    updateHttpTool(index, { name: trimmed });
  }

  function handleHttpSchemaChange(index: number, rowId: string, raw: string) {
    setSchemaDraftById((prev) => ({ ...prev, [rowId]: raw }));
    const trimmed = raw.trim();
    if (!trimmed) {
      setSchemaErrorById((prev) => ({
        ...prev,
        [rowId]: 'Schema must be a JSON object (e.g. { "type": "object", "properties": {} }).',
      }));
      return;
    }
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (!isPlainObject(parsed)) {
        setSchemaErrorById((prev) => ({
          ...prev,
          [rowId]: "Parameters schema must be a JSON object.",
        }));
        return;
      }
      setSchemaErrorById((prev) => ({ ...prev, [rowId]: null }));
      const currentName =
        lastHttpSigsRef.current[rowId]?.name ?? httpTools[index]?.name ?? "";
      lastHttpSigsRef.current[rowId] = { name: currentName, schema: safeStringify(parsed) };
      updateHttpTool(index, { parameters_schema: parsed });
    } catch (err) {
      setSchemaErrorById((prev) => ({
        ...prev,
        [rowId]: err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON.",
      }));
    }
  }

  return (
    <div className="space-y-3">
      {/* OpenAPI Bindings */}
      <div
        className={`space-y-2.5 rounded-lg border border-slate-800 bg-slate-900/70 p-3 ${
          disabled ? "opacity-75" : ""
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
            <Link2 className="h-3.5 w-3.5 text-sky-400" />
            <span>OpenAPI Tool Bindings</span>
          </span>
          <button
            type="button"
            disabled={disabled}
            onClick={handleAddOpenApi}
            className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-950/40 px-2 py-0.5 text-[10px] font-medium text-sky-300 transition hover:bg-sky-900/50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Plus className="h-2.5 w-2.5" />
            Add Spec
          </button>
        </div>

        {openapiTools.length === 0 ? (
          <div className="rounded border border-dashed border-slate-700 bg-slate-950/60 px-2.5 py-2 text-[10px] text-slate-500">
            No OpenAPI specs bound to this agent.
          </div>
        ) : (
          <div className="space-y-2.5">
            {openapiTools.map((binding, index) => {
              const rowId = openApiRowIds[index] ?? `openapi-fallback-${index}`;
              const previewed = previewToolsById[rowId] ?? [];
              const isLoading = Boolean(previewLoadingById[rowId]);
              const previewError = previewErrorById[rowId] ?? null;
              const selectedOps = binding.allowed_operations ?? [];
              const previewedNames = new Set(previewed.map((t) => t.name));
              const extraSelectedOps = selectedOps.filter((op) => !previewedNames.has(op));

              return (
                <div
                  key={rowId}
                  className="space-y-2 rounded-md border border-slate-800 bg-slate-950/70 p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] font-semibold uppercase tracking-wide text-slate-400">
                      OpenAPI Spec #{index + 1}
                    </span>
                    <button
                      type="button"
                      disabled={disabled}
                      onClick={() => handleRemoveOpenApi(index)}
                      title="Remove OpenAPI binding"
                      className="inline-flex h-5 w-5 items-center justify-center rounded border border-slate-700 bg-slate-900 text-slate-400 transition hover:border-rose-500/40 hover:bg-rose-950/40 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>

                  <div>
                    <label className="mb-1 block text-[10px] font-medium text-slate-400">
                      Spec URL
                    </label>
                    <input
                      type="url"
                      disabled={disabled}
                      value={binding.spec_url}
                      placeholder="https://api.example.com/openapi.json"
                      onChange={(e) => updateOpenApi(index, { spec_url: e.target.value })}
                      className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                    />
                  </div>

                  <button
                    type="button"
                    disabled={disabled || !hasToken || !binding.spec_url.trim() || isLoading}
                    onClick={() => void handlePreviewOpenApi(index, rowId)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded border border-sky-500/40 bg-sky-950/40 px-2.5 py-1 text-[10px] font-medium text-sky-300 transition hover:bg-sky-900/50 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <RefreshCw className={`h-2.5 w-2.5 ${isLoading ? "animate-spin" : ""}`} />
                    {isLoading ? "Loading Operations..." : "Preview Operations"}
                  </button>

                  {previewError && (
                    <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
                      {previewError}
                    </div>
                  )}

                  {(previewed.length > 0 || extraSelectedOps.length > 0) && (
                    <div className="space-y-1">
                      <div className="flex flex-wrap gap-1">
                        {previewed.map((tool) => {
                          const active = selectedOps.includes(tool.name);
                          return (
                            <button
                              key={tool.name}
                              type="button"
                              disabled={disabled}
                              title={tool.description || tool.name}
                              onClick={() => toggleOpenApiOperation(index, tool.name)}
                              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition disabled:cursor-not-allowed disabled:opacity-60 ${
                                active
                                  ? "border-sky-500/60 bg-sky-500/20 text-sky-200"
                                  : "border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500"
                              }`}
                            >
                              {tool.name}
                            </button>
                          );
                        })}
                        {extraSelectedOps.map((op) => (
                          <button
                            key={op}
                            type="button"
                            disabled={disabled}
                            onClick={() => toggleOpenApiOperation(index, op)}
                            className="rounded border border-sky-500/60 bg-sky-500/20 px-1.5 py-0.5 font-mono text-[10px] text-sky-200 transition hover:border-rose-500/50 hover:bg-rose-950/40 hover:text-rose-200 disabled:cursor-not-allowed disabled:opacity-60"
                          >
                            {op} ×
                          </button>
                        ))}
                      </div>
                      <p className="text-[10px] text-slate-500">
                        None selected = allow all operations
                      </p>
                    </div>
                  )}

                  {previewed.length === 0 && extraSelectedOps.length === 0 && (
                    <p className="text-[10px] text-slate-500">
                      None selected = allow all operations
                    </p>
                  )}

                  <InspectorKeySection
                    label="API Auth Key"
                    selectedKeyId={binding.auth_api_key_id ?? null}
                    defaultProvider="custom"
                    disabled={disabled}
                    hasToken={hasToken}
                    onSelectKey={(id) => updateOpenApi(index, { auth_api_key_id: id })}
                  />

                  <InspectorOAuthSection
                    label="OAuth2 Connection"
                    selectedConnectionId={binding.oauth_connection_id ?? null}
                    disabled={disabled}
                    hasToken={hasToken}
                    onSelectConnection={(id) =>
                      updateOpenApi(index, { oauth_connection_id: id })
                    }
                  />

                  <div className="grid grid-cols-3 gap-1.5">
                    <div className="col-span-2">
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        Header Name
                      </label>
                      <input
                        type="text"
                        disabled={disabled}
                        value={binding.auth_header_name}
                        onChange={(e) =>
                          updateOpenApi(index, { auth_header_name: e.target.value })
                        }
                        onBlur={(e) => {
                          if (!e.target.value.trim()) {
                            updateOpenApi(index, { auth_header_name: "Authorization" });
                          }
                        }}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        Auth Scheme
                      </label>
                      <select
                        disabled={disabled}
                        value={binding.auth_scheme}
                        onChange={(e) =>
                          updateOpenApi(index, { auth_scheme: e.target.value as AuthScheme })
                        }
                        className="w-full rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {AUTH_SCHEMES.map((scheme) => (
                          <option key={scheme} value={scheme}>
                            {scheme}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Custom HTTP Tools */}
      <div
        className={`space-y-2.5 rounded-lg border border-slate-800 bg-slate-900/70 p-3 ${
          disabled ? "opacity-75" : ""
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
            <Globe className="h-3.5 w-3.5 text-emerald-400" />
            <span>Custom HTTP Tools</span>
          </span>
          <button
            type="button"
            disabled={disabled}
            onClick={handleAddHttpTool}
            className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-950/40 px-2 py-0.5 text-[10px] font-medium text-emerald-300 transition hover:bg-emerald-900/50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Plus className="h-2.5 w-2.5" />
            Add Tool
          </button>
        </div>

        {httpTools.length === 0 ? (
          <div className="rounded border border-dashed border-slate-700 bg-slate-950/60 px-2.5 py-2 text-[10px] text-slate-500">
            No custom HTTP tools configured.
          </div>
        ) : (
          <div className="space-y-2.5">
            {httpTools.map((tool, index) => {
              const rowId = httpRowIds[index] ?? `http-fallback-${index}`;
              const nameDraft = nameDraftById[rowId] ?? tool.name;
              const nameError = nameErrorById[rowId] ?? null;
              const schemaDraft = schemaDraftById[rowId] ?? formatSchema(tool.parameters_schema);
              const schemaError = schemaErrorById[rowId] ?? null;

              return (
                <div
                  key={rowId}
                  className="space-y-2 rounded-md border border-slate-800 bg-slate-950/70 p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-[10px] font-semibold text-emerald-300">
                      {tool.name}
                    </span>
                    <button
                      type="button"
                      disabled={disabled}
                      onClick={() => handleRemoveHttpTool(index)}
                      title="Remove HTTP tool"
                      className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded border border-slate-700 bg-slate-900 text-slate-400 transition hover:border-rose-500/40 hover:bg-rose-950/40 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>

                  <div>
                    <label className="mb-1 block text-[10px] font-medium text-slate-400">
                      Tool Name
                    </label>
                    <input
                      type="text"
                      disabled={disabled}
                      value={nameDraft}
                      placeholder="get_weather"
                      onChange={(e) => handleHttpNameChange(index, rowId, e.target.value)}
                      className={`w-full rounded border bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${
                        nameError
                          ? "border-rose-500/60 focus:border-rose-500"
                          : "border-slate-700 focus:border-emerald-500"
                      }`}
                    />
                    {nameError && (
                      <div className="mt-1 rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
                        {nameError}
                      </div>
                    )}
                  </div>

                  <div>
                    <label className="mb-1 block text-[10px] font-medium text-slate-400">
                      Description
                    </label>
                    <input
                      type="text"
                      disabled={disabled}
                      value={tool.description}
                      placeholder="Describe when the agent should call this tool"
                      onChange={(e) => updateHttpTool(index, { description: e.target.value })}
                      className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                    />
                  </div>

                  <div className="grid grid-cols-3 gap-1.5">
                    <div>
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        Method
                      </label>
                      <select
                        disabled={disabled}
                        value={tool.method}
                        onChange={(e) =>
                          updateHttpTool(index, { method: e.target.value as HttpMethod })
                        }
                        className="w-full rounded border border-slate-700 bg-slate-900 px-1.5 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {HTTP_METHODS.map((method) => (
                          <option key={method} value={method}>
                            {method}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="col-span-2">
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        URL
                      </label>
                      <input
                        type="url"
                        disabled={disabled}
                        value={tool.url}
                        placeholder="https://api.example.com/items/{id}"
                        onChange={(e) => updateHttpTool(index, { url: e.target.value })}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      />
                    </div>
                  </div>

                  <InspectorKeySection
                    label="API Auth Key"
                    selectedKeyId={tool.auth_api_key_id ?? null}
                    defaultProvider="custom"
                    disabled={disabled}
                    hasToken={hasToken}
                    onSelectKey={(id) => updateHttpTool(index, { auth_api_key_id: id })}
                  />

                  <InspectorOAuthSection
                    label="OAuth2 Connection"
                    selectedConnectionId={tool.oauth_connection_id ?? null}
                    disabled={disabled}
                    hasToken={hasToken}
                    onSelectConnection={(id) =>
                      updateHttpTool(index, { oauth_connection_id: id })
                    }
                  />

                  <div className="grid grid-cols-3 gap-1.5">
                    <div className="col-span-2">
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        Header Name
                      </label>
                      <input
                        type="text"
                        disabled={disabled}
                        value={tool.auth_header_name}
                        onChange={(e) =>
                          updateHttpTool(index, { auth_header_name: e.target.value })
                        }
                        onBlur={(e) => {
                          if (!e.target.value.trim()) {
                            updateHttpTool(index, { auth_header_name: "Authorization" });
                          }
                        }}
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[10px] font-medium text-slate-400">
                        Auth Scheme
                      </label>
                      <select
                        disabled={disabled}
                        value={tool.auth_scheme}
                        onChange={(e) =>
                          updateHttpTool(index, { auth_scheme: e.target.value as AuthScheme })
                        }
                        className="w-full rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {AUTH_SCHEMES.map((scheme) => (
                          <option key={scheme} value={scheme}>
                            {scheme}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="space-y-1">
                    <label className="block text-[10px] font-medium text-slate-400">
                      Parameters Schema (JSON)
                    </label>
                    <textarea
                      rows={4}
                      disabled={disabled}
                      value={schemaDraft}
                      onChange={(e) => handleHttpSchemaChange(index, rowId, e.target.value)}
                      placeholder={'{\n  "type": "object",\n  "properties": {}\n}'}
                      className={`w-full rounded border bg-slate-900 p-2 font-mono text-[10px] text-slate-100 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${
                        schemaError
                          ? "border-rose-500/60 focus:border-rose-500"
                          : "border-slate-700 focus:border-emerald-500"
                      }`}
                    />
                    {schemaError && (
                      <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
                        {schemaError}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
