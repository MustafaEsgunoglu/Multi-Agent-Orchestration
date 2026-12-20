"use client";

import { Plus, Sliders, Trash2 } from "lucide-react";
import { useRef, useState } from "react";

const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
const BODY_HIGHLIGHT_METHODS = new Set(["POST", "PUT", "PATCH"]);

type HttpMethod = (typeof HTTP_METHODS)[number];

interface KvRow {
  id: number;
  key: string;
  value: string;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function recordToRows(raw: unknown, startId: number): { rows: KvRow[]; nextId: number } {
  if (!isPlainObject(raw)) {
    return { rows: [], nextId: startId };
  }
  let nextId = startId;
  const rows: KvRow[] = [];
  for (const [key, value] of Object.entries(raw)) {
    rows.push({
      id: nextId++,
      key,
      value: typeof value === "string" ? value : String(value ?? ""),
    });
  }
  return { rows, nextId };
}

function rowsToRecord(rows: KvRow[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of rows) {
    const trimmedKey = row.key.trim();
    if (trimmedKey.length > 0) {
      out[trimmedKey] = row.value;
    }
  }
  return out;
}

function formatBodyInitial(body: unknown): string {
  if (body === undefined) return "";
  try {
    return JSON.stringify(body, null, 2);
  } catch {
    return "";
  }
}

interface KeyValueEditorProps {
  label: string;
  addLabel: string;
  keyPlaceholder: string;
  valuePlaceholder: string;
  rows: KvRow[];
  disabled: boolean;
  onAdd: () => void;
  onUpdate: (id: number, field: "key" | "value", nextValue: string) => void;
  onRemove: (id: number) => void;
}

function KeyValueEditor({
  label,
  addLabel,
  keyPlaceholder,
  valuePlaceholder,
  rows,
  disabled,
  onAdd,
  onUpdate,
  onRemove,
}: KeyValueEditorProps) {
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-medium text-slate-400">{label}</span>
        <button
          type="button"
          disabled={disabled}
          onClick={onAdd}
          className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-950/40 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300 transition hover:bg-emerald-900/50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Plus className="h-2.5 w-2.5" />
          {addLabel}
        </button>
      </div>

      {rows.length === 0 ? (
        <div className="rounded border border-dashed border-slate-700 bg-slate-950/60 px-2 py-1.5 text-[10px] text-slate-500">
          None configured.
        </div>
      ) : (
        <div className="space-y-1.5">
          {rows.map((row) => (
            <div key={row.id} className="flex items-center gap-1">
              <input
                type="text"
                disabled={disabled}
                value={row.key}
                placeholder={keyPlaceholder}
                onChange={(e) => onUpdate(row.id, "key", e.target.value)}
                className="w-2/5 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
              />
              <input
                type="text"
                disabled={disabled}
                value={row.value}
                placeholder={valuePlaceholder}
                onChange={(e) => onUpdate(row.id, "value", e.target.value)}
                className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[10px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
              />
              <button
                type="button"
                disabled={disabled}
                onClick={() => onRemove(row.id)}
                title="Remove row"
                className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded border border-slate-700 bg-slate-900 text-slate-400 transition hover:border-rose-500/40 hover:bg-rose-950/40 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function InspectorToolParamsSection(props: {
  toolKind: "http" | "openapi" | "mcp";
  staticParams: Record<string, unknown>;
  onChangeStaticParams: (next: Record<string, unknown>) => void;
  disabled?: boolean;
}) {
  const { toolKind, staticParams, onChangeStaticParams, disabled = false } = props;

  const initialHeaders = recordToRows(staticParams.headers, 1);
  const initialParams = recordToRows(staticParams.params, initialHeaders.nextId);
  const nextRowIdRef = useRef<number>(initialParams.nextId);

  const [headerRows, setHeaderRows] = useState<KvRow[]>(() => initialHeaders.rows);
  const [paramRows, setParamRows] = useState<KvRow[]>(() => initialParams.rows);
  const [bodyText, setBodyText] = useState<string>(() => formatBodyInitial(staticParams.body));
  const [bodyError, setBodyError] = useState<string | null>(null);

  const [argsText, setArgsText] = useState<string>(() => {
    try {
      return JSON.stringify(staticParams, null, 2);
    } catch {
      return "{}";
    }
  });
  const [argsError, setArgsError] = useState<string | null>(null);

  const currentMethodRaw =
    typeof staticParams.method === "string" ? staticParams.method.toUpperCase() : "GET";
  const currentMethod: HttpMethod = HTTP_METHODS.includes(currentMethodRaw as HttpMethod)
    ? (currentMethodRaw as HttpMethod)
    : "GET";
  const bodyHighlighted = BODY_HIGHLIGHT_METHODS.has(currentMethod);

  function commitRecordField(field: "headers" | "params", rows: KvRow[]) {
    const record = rowsToRecord(rows);
    const next = { ...staticParams };
    if (Object.keys(record).length > 0) {
      next[field] = record;
    } else {
      delete next[field];
    }
    onChangeStaticParams(next);
  }

  function handleAddHeader() {
    const id = nextRowIdRef.current++;
    setHeaderRows((prev) => [...prev, { id, key: "", value: "" }]);
  }

  function handleUpdateHeader(id: number, field: "key" | "value", value: string) {
    const nextRows = headerRows.map((row) => (row.id === id ? { ...row, [field]: value } : row));
    setHeaderRows(nextRows);
    commitRecordField("headers", nextRows);
  }

  function handleRemoveHeader(id: number) {
    const nextRows = headerRows.filter((row) => row.id !== id);
    setHeaderRows(nextRows);
    commitRecordField("headers", nextRows);
  }

  function handleAddParam() {
    const id = nextRowIdRef.current++;
    setParamRows((prev) => [...prev, { id, key: "", value: "" }]);
  }

  function handleUpdateParam(id: number, field: "key" | "value", value: string) {
    const nextRows = paramRows.map((row) => (row.id === id ? { ...row, [field]: value } : row));
    setParamRows(nextRows);
    commitRecordField("params", nextRows);
  }

  function handleRemoveParam(id: number) {
    const nextRows = paramRows.filter((row) => row.id !== id);
    setParamRows(nextRows);
    commitRecordField("params", nextRows);
  }

  function handleBodyChange(raw: string) {
    setBodyText(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      setBodyError(null);
      const next = { ...staticParams };
      delete next.body;
      onChangeStaticParams(next);
      return;
    }
    try {
      const parsed: unknown = JSON.parse(trimmed);
      setBodyError(null);
      onChangeStaticParams({ ...staticParams, body: parsed });
    } catch (err) {
      setBodyError(err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON.");
    }
  }

  function handleArgsChange(raw: string) {
    setArgsText(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      setArgsError(null);
      onChangeStaticParams({});
      return;
    }
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (!isPlainObject(parsed)) {
        setArgsError("Arguments must be a JSON object (e.g. { \"key\": \"value\" }).");
        return;
      }
      setArgsError(null);
      onChangeStaticParams(parsed);
    } catch (err) {
      setArgsError(err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON.");
    }
  }

  return (
    <div
      className={`space-y-3 rounded-lg border border-slate-800 bg-slate-900/70 p-3 ${
        disabled ? "opacity-75" : ""
      }`}
    >
      <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
        <Sliders className="h-3.5 w-3.5 text-sky-400" />
        <span>
          {toolKind === "http" ? "HTTP Request Parameters" : "Static Tool Arguments"}
        </span>
      </div>

      {toolKind === "http" ? (
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-[10px] font-medium text-slate-400">Method</label>
            <select
              disabled={disabled}
              value={currentMethod}
              onChange={(e) =>
                onChangeStaticParams({
                  ...staticParams,
                  method: e.target.value,
                })
              }
              className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-[11px] text-slate-100 focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
            >
              {HTTP_METHODS.map((method) => (
                <option key={method} value={method}>
                  {method}
                </option>
              ))}
            </select>
          </div>

          <KeyValueEditor
            label="Headers"
            addLabel="Add Header"
            keyPlaceholder="Header-Name"
            valuePlaceholder="value"
            rows={headerRows}
            disabled={disabled}
            onAdd={handleAddHeader}
            onUpdate={handleUpdateHeader}
            onRemove={handleRemoveHeader}
          />

          <KeyValueEditor
            label="Query Params"
            addLabel="Add Param"
            keyPlaceholder="param"
            valuePlaceholder="value"
            rows={paramRows}
            disabled={disabled}
            onAdd={handleAddParam}
            onUpdate={handleUpdateParam}
            onRemove={handleRemoveParam}
          />

          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <label
                className={`text-[10px] font-medium ${
                  bodyHighlighted ? "text-sky-300" : "text-slate-400"
                }`}
              >
                JSON Body {bodyHighlighted ? "(recommended)" : "(optional)"}
              </label>
            </div>
            <textarea
              rows={5}
              disabled={disabled}
              value={bodyText}
              onChange={(e) => handleBodyChange(e.target.value)}
              placeholder={'{\n  "query": "{{last_output}}"\n}'}
              className={`w-full rounded border bg-slate-950 p-2 font-mono text-[10px] text-slate-100 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${
                bodyError
                  ? "border-rose-500/60 focus:border-rose-500"
                  : bodyHighlighted
                    ? "border-sky-500/40 focus:border-sky-500"
                    : "border-slate-700 focus:border-sky-500"
              }`}
            />
            {bodyError && (
              <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
                {bodyError}
              </div>
            )}
            <p className="text-[10px] leading-relaxed text-slate-500">
              Supports templates: <code className="text-slate-400">{"{{last_output}}"}</code>,{" "}
              <code className="text-slate-400">{"{{input.*}}"}</code>,{" "}
              <code className="text-slate-400">{"{{context.*}}"}</code>. Leave empty to omit.
            </p>
          </div>
        </div>
      ) : (
        <div className="space-y-1">
          <label className="block text-[10px] font-medium text-slate-400">
            JSON Arguments
          </label>
          <textarea
            rows={6}
            disabled={disabled}
            value={argsText}
            onChange={(e) => handleArgsChange(e.target.value)}
            placeholder={'{\n  "query": "{{last_output}}"\n}'}
            className={`w-full rounded border bg-slate-950 p-2 font-mono text-[10px] text-slate-100 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${
              argsError
                ? "border-rose-500/60 focus:border-rose-500"
                : "border-slate-700 focus:border-sky-500"
            }`}
          />
          {argsError && (
            <div className="rounded border border-rose-500/40 bg-rose-950/50 px-2 py-1 text-[10px] text-rose-300">
              {argsError}
            </div>
          )}
          <p className="text-[10px] leading-relaxed text-slate-500">
            Supports templates: <code className="text-slate-400">{"{{last_output}}"}</code>,{" "}
            <code className="text-slate-400">{"{{input.*}}"}</code>,{" "}
            <code className="text-slate-400">{"{{context.*}}"}</code>.
          </p>
        </div>
      )}
    </div>
  );
}
