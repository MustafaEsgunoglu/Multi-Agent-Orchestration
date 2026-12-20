"use client";

import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Download,
  FileText,
  Loader2,
  Maximize2,
  Minimize2,
  Paperclip,
  RotateCcw,
  TerminalSquare,
  X,
  Zap,
  ZoomIn,
} from "lucide-react";
import {
  type ChangeEvent,
  type DragEvent,
  type KeyboardEvent,
  type MouseEvent,
  useEffect,
  useRef,
  useState,
} from "react";

import {
  type RunArtifact,
  type RunAttachment,
  parseRunAttachment,
} from "@/lib/api";

export interface RunStudioPanelProps {
  prompt: string;
  onPromptChange: (value: string) => void;
  attachments: RunAttachment[];
  onAddAttachments: (items: RunAttachment[]) => void;
  onRemoveAttachment: (id: string) => void;
  output: string | null;
  artifacts: RunArtifact[];
  isRunning: boolean;
  totalTokens: number;
  totalCostUsd: number;
  expanded: boolean;
  onToggleExpanded: () => void;
  onRun: () => void;
  onReset: () => void;
}

const DEFAULT_HEIGHT = 260;
const MIN_HEIGHT = 180;
const ACCEPTED_FILE_TYPES =
  ".pdf,.txt,.md,.csv,.json,image/png,image/jpeg,image/webp";

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function RunStudioPanel({
  prompt,
  onPromptChange,
  attachments,
  onAddAttachments,
  onRemoveAttachment,
  output,
  artifacts,
  isRunning,
  totalTokens,
  totalCostUsd,
  expanded,
  onToggleExpanded,
  onRun,
  onReset,
}: RunStudioPanelProps) {
  const [height, setHeight] = useState(DEFAULT_HEIGHT);
  const [fullscreen, setFullscreen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [isDraggingFiles, setIsDraggingFiles] = useState(false);
  const [copied, setCopied] = useState(false);
  const [lightboxArtifact, setLightboxArtifact] = useState<RunArtifact | null>(
    null,
  );

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const resizeCleanupRef = useRef<(() => void) | null>(null);
  const copiedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      resizeCleanupRef.current?.();
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!fullscreen && !lightboxArtifact) return;
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (lightboxArtifact) {
        setLightboxArtifact(null);
      } else if (fullscreen) {
        setFullscreen(false);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [fullscreen, lightboxArtifact]);

  function startResize(e: MouseEvent<HTMLDivElement>) {
    e.preventDefault();
    resizeCleanupRef.current?.();

    const startY = e.clientY;
    const startHeight = height;

    const handleMouseMove = (moveEvent: globalThis.MouseEvent) => {
      const maxHeight = Math.max(260, Math.round(window.innerHeight * 0.78));
      const nextHeight = startHeight + (startY - moveEvent.clientY);
      setHeight(Math.min(maxHeight, Math.max(MIN_HEIGHT, nextHeight)));
    };

    const cleanup = () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
      resizeCleanupRef.current = null;
    };

    const handleMouseUp = () => {
      cleanup();
    };

    window.addEventListener("mousemove", handleMouseMove);
    window.addEventListener("mouseup", handleMouseUp);
    resizeCleanupRef.current = cleanup;
  }

  async function processFiles(fileList: FileList | File[]) {
    const files = Array.from(fileList);
    if (files.length === 0) return;

    setUploading(true);
    setUploadError(null);
    const parsed: RunAttachment[] = [];
    const errors: string[] = [];

    for (const file of files) {
      try {
        const attachment = await parseRunAttachment(file);
        parsed.push(attachment);
      } catch (err) {
        const msg =
          err instanceof Error ? err.message : `Failed to parse '${file.name}'`;
        errors.push(msg);
      }
    }

    if (parsed.length > 0) {
      onAddAttachments(parsed);
    }
    if (errors.length > 0) {
      setUploadError(errors.join(" • "));
    }
    setUploading(false);
  }

  function handleFileInputChange(e: ChangeEvent<HTMLInputElement>) {
    if (e.target.files && e.target.files.length > 0) {
      void processFiles(e.target.files);
    }
    e.target.value = "";
  }

  function handleDragOver(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    if (!isDraggingFiles) setIsDraggingFiles(true);
  }

  function handleDragLeave(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setIsDraggingFiles(false);
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setIsDraggingFiles(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      void processFiles(e.dataTransfer.files);
    }
  }

  function handlePromptKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      if (!isRunning) onRun();
    }
  }

  async function handleCopyOutput() {
    if (!output) return;
    try {
      await navigator.clipboard.writeText(output);
      setCopied(true);
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
      copiedTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        copiedTimerRef.current = null;
      }, 1800);
    } catch {
      // Clipboard API may be unavailable in restricted contexts
    }
  }

  function handleDownloadMarkdown() {
    if (!output) return;
    const blob = new Blob([output], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "workflow-output.md";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  function handleToggleFullscreen() {
    if (!fullscreen && !expanded) {
      onToggleExpanded();
    }
    setFullscreen((prev) => !prev);
  }

  function handleToggleCollapsed() {
    if (fullscreen) {
      setFullscreen(false);
      return;
    }
    onToggleExpanded();
  }

  const isBodyVisible = expanded || fullscreen;

  const panelContent = (
    <section
      className={
        fullscreen
          ? "fixed inset-4 z-50 flex flex-col overflow-hidden rounded-xl border border-slate-700 bg-slate-950 shadow-2xl"
          : "flex shrink-0 flex-col border-t border-slate-800 bg-slate-950/95"
      }
      style={!fullscreen && expanded ? { height } : undefined}
    >
      {expanded && !fullscreen && (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label="Resize Run & Output panel"
          onMouseDown={startResize}
          className="h-1.5 w-full cursor-row-resize bg-transparent transition-colors hover:bg-sky-500/40"
        />
      )}

      {/* Header bar */}
      <div className="flex h-10 shrink-0 items-center justify-between gap-3 border-b border-slate-800/80 px-4">
        <div className="flex min-w-0 items-center gap-2.5">
          <TerminalSquare className="h-4 w-4 shrink-0 text-emerald-400" />
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            RUN &amp; OUTPUT
          </h2>
          {attachments.length > 0 && (
            <span className="inline-flex items-center rounded-full border border-sky-500/40 bg-sky-950/60 px-2 py-0.5 text-[10px] font-medium text-sky-300">
              {attachments.length}{" "}
              {attachments.length === 1 ? "attachment" : "attachments"}
            </span>
          )}
          <span className="hidden truncate font-mono text-[11px] text-slate-400 sm:inline">
            Tokens: {totalTokens.toLocaleString()} • ${totalCostUsd.toFixed(4)}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={onReset}
            title="Reset run state"
            aria-label="Reset run state"
            className="inline-flex items-center justify-center rounded border border-slate-800 bg-slate-900 p-1.5 text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100"
          >
            <RotateCcw className="h-3.5 w-3.5" />
          </button>

          <button
            type="button"
            onClick={handleToggleFullscreen}
            title={fullscreen ? "Exit fullscreen" : "Maximize panel"}
            aria-label={fullscreen ? "Exit fullscreen" : "Maximize panel"}
            className="inline-flex items-center justify-center rounded border border-slate-800 bg-slate-900 p-1.5 text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100"
          >
            {fullscreen ? (
              <Minimize2 className="h-3.5 w-3.5" />
            ) : (
              <Maximize2 className="h-3.5 w-3.5" />
            )}
          </button>

          <button
            type="button"
            onClick={handleToggleCollapsed}
            aria-expanded={isBodyVisible}
            aria-label={isBodyVisible ? "Collapse panel" : "Expand panel"}
            className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100"
          >
            {isBodyVisible ? (
              <>
                <ChevronDown className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Collapse</span>
              </>
            ) : (
              <>
                <ChevronUp className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Expand</span>
              </>
            )}
          </button>

          <button
            type="button"
            disabled={isRunning}
            onClick={onRun}
            className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isRunning ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>Running...</span>
              </>
            ) : (
              <>
                <Zap className="h-3.5 w-3.5" />
                <span>Run Live</span>
              </>
            )}
          </button>
        </div>
      </div>

      {/* Two-column body */}
      {isBodyVisible && (
        <div className="grid min-h-0 flex-1 grid-cols-1 divide-y divide-slate-800 overflow-hidden md:grid-cols-2 md:divide-x md:divide-y-0">
          {/* Left — INPUT pane */}
          <div
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            className={`relative flex min-h-0 flex-col bg-slate-950/60 transition-colors ${
              isDraggingFiles
                ? "ring-2 ring-inset ring-sky-500 bg-sky-950/20"
                : ""
            }`}
          >
            <div className="flex h-8 shrink-0 items-center justify-between border-b border-slate-800/70 px-3">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                INPUT
              </span>
              <span className="text-[10px] text-slate-500">
                Ctrl+Enter / Cmd+Enter to run
              </span>
            </div>

            <textarea
              value={prompt}
              onChange={(e) => onPromptChange(e.target.value)}
              onKeyDown={handlePromptKeyDown}
              placeholder="Enter prompt or instructions for the workflow... Drop PDF, text, or image files here."
              className="min-h-0 flex-1 resize-none bg-transparent px-3 py-2.5 text-xs leading-relaxed text-slate-100 placeholder:text-slate-500 focus:outline-none"
            />

            {attachments.length > 0 && (
              <div className="flex shrink-0 flex-wrap gap-1.5 border-t border-slate-800/60 px-3 py-2">
                {attachments.map((att) => (
                  <div
                    key={att.id}
                    className="group flex max-w-full items-center gap-2 rounded-md border border-slate-700/80 bg-slate-900 px-2 py-1 text-[11px] text-slate-200"
                  >
                    {att.kind === "image" && att.data_url ? (
                      <img
                        src={att.data_url}
                        alt={att.filename}
                        className="h-8 w-8 shrink-0 rounded object-cover"
                      />
                    ) : (
                      <div className="relative flex h-8 w-8 shrink-0 items-center justify-center rounded border border-slate-700 bg-slate-800 text-sky-400">
                        <FileText className="h-4 w-4" />
                        {att.truncated && (
                          <span
                            title="Document text was truncated"
                            className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-amber-400 ring-1 ring-slate-900"
                          />
                        )}
                      </div>
                    )}

                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="max-w-[140px] truncate font-medium text-slate-200">
                          {att.filename}
                        </span>
                        {att.kind === "document" && att.page_count != null && (
                          <span className="rounded bg-slate-800 px-1 py-0.5 font-mono text-[9px] text-slate-300">
                            {att.page_count}p
                          </span>
                        )}
                      </div>
                      <span className="text-[10px] text-slate-500">
                        {formatFileSize(att.size_bytes)}
                        {att.truncated ? " • truncated" : ""}
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => onRemoveAttachment(att.id)}
                      aria-label={`Remove ${att.filename}`}
                      className="ml-0.5 rounded p-0.5 text-slate-500 transition-colors hover:bg-slate-800 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {uploadError && (
              <div className="flex shrink-0 items-center justify-between gap-2 border-t border-rose-500/30 bg-rose-950/40 px-3 py-1.5 text-[11px] text-rose-200">
                <span className="truncate">{uploadError}</span>
                <button
                  type="button"
                  onClick={() => setUploadError(null)}
                  aria-label="Dismiss upload error"
                  className="shrink-0 text-rose-300 hover:text-rose-100"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            )}

            <div className="flex h-9 shrink-0 items-center justify-between border-t border-slate-800/70 px-3">
              <div className="flex items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept={ACCEPTED_FILE_TYPES}
                  onChange={handleFileInputChange}
                  className="hidden"
                />
                <button
                  type="button"
                  disabled={uploading}
                  onClick={() => fileInputRef.current?.click()}
                  className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-200 transition-colors hover:border-sky-500/50 hover:text-sky-200 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {uploading ? (
                    <Loader2 className="h-3 w-3 animate-spin text-sky-400" />
                  ) : (
                    <Paperclip className="h-3 w-3 text-sky-400" />
                  )}
                  <span>+ Attach File / Image</span>
                </button>
              </div>
              <span className="text-[10px] text-slate-500">
                PDF, TXT, MD, CSV, JSON, PNG, JPG, WEBP
              </span>
            </div>
          </div>

          {/* Right — OUTPUT pane */}
          <div className="flex min-h-0 flex-col bg-slate-950/40">
            <div className="flex h-8 shrink-0 items-center justify-between border-b border-slate-800/70 px-3">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                OUTPUT
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={!output}
                  onClick={() => void handleCopyOutput()}
                  className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {copied ? (
                    <>
                      <Check className="h-3 w-3 text-emerald-400" />
                      <span className="text-emerald-300">Copied!</span>
                    </>
                  ) : (
                    <>
                      <Copy className="h-3 w-3" />
                      <span>Copy</span>
                    </>
                  )}
                </button>
                <button
                  type="button"
                  disabled={!output}
                  onClick={handleDownloadMarkdown}
                  className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-300 transition-colors hover:border-slate-700 hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Download className="h-3 w-3" />
                  <span>Download .md</span>
                </button>
              </div>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2.5">
              {!output && artifacts.length === 0 && !isRunning && (
                <div className="flex h-full min-h-[80px] items-center justify-center text-center text-xs text-slate-500">
                  Run the workflow to see output and generated artifacts here.
                </div>
              )}

              {isRunning && !output && (
                <div className="flex items-center gap-2 text-xs text-slate-300">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-400" />
                  <span>Executing workflow...</span>
                </div>
              )}

              {output && (
                <div className="whitespace-pre-wrap break-words text-xs leading-relaxed text-slate-200">
                  {output}
                </div>
              )}

              {artifacts.length > 0 && (
                <div className={output ? "mt-4 border-t border-slate-800/80 pt-3" : ""}>
                  <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    Artifacts ({artifacts.length})
                  </p>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    {artifacts.map((artifact) => (
                      <div
                        key={artifact.id}
                        className="overflow-hidden rounded-lg border border-slate-800 bg-slate-900/80"
                      >
                        {artifact.kind === "image" ? (
                          <button
                            type="button"
                            onClick={() => setLightboxArtifact(artifact)}
                            className="group relative block w-full overflow-hidden bg-slate-950 focus:outline-none"
                          >
                            <img
                              src={artifact.data_url}
                              alt={artifact.filename}
                              className="h-44 w-full object-contain transition-transform group-hover:scale-[1.02]"
                            />
                            <span className="absolute right-2 top-2 inline-flex items-center gap-1 rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-slate-100 opacity-0 transition-opacity group-hover:opacity-100">
                              <ZoomIn className="h-3 w-3" />
                              Zoom
                            </span>
                          </button>
                        ) : (
                          <div className="flex h-28 items-center justify-center bg-slate-950 text-slate-400">
                            <FileText className="h-8 w-8" />
                          </div>
                        )}

                        <div className="flex items-center justify-between gap-2 border-t border-slate-800 px-2.5 py-2">
                          <div className="min-w-0">
                            <p className="truncate text-[11px] font-medium text-slate-200">
                              {artifact.filename}
                            </p>
                            {artifact.model && (
                              <p className="truncate font-mono text-[10px] text-slate-500">
                                {artifact.model}
                              </p>
                            )}
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            {artifact.kind === "image" && (
                              <button
                                type="button"
                                onClick={() => setLightboxArtifact(artifact)}
                                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[10px] font-medium text-slate-200 transition-colors hover:border-sky-500/50 hover:text-sky-200"
                              >
                                <ZoomIn className="h-3 w-3" />
                                Zoom
                              </button>
                            )}
                            <a
                              href={artifact.data_url}
                              download={artifact.filename}
                              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[10px] font-medium text-slate-200 transition-colors hover:border-emerald-500/50 hover:text-emerald-200"
                            >
                              <Download className="h-3 w-3" />
                              Download
                            </a>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );

  return (
    <>
      {fullscreen && (
        <div
          className="fixed inset-0 z-40 bg-black/70 backdrop-blur-sm"
          onClick={() => setFullscreen(false)}
          aria-hidden="true"
        />
      )}

      {panelContent}

      {lightboxArtifact && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Preview ${lightboxArtifact.filename}`}
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/85 p-6 backdrop-blur-sm"
          onClick={() => setLightboxArtifact(null)}
        >
          <div
            className="flex max-h-full max-w-5xl flex-col overflow-hidden rounded-xl border border-slate-700 bg-slate-950 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-slate-800 px-4 py-2.5">
              <div className="min-w-0">
                <p className="truncate text-xs font-semibold text-slate-100">
                  {lightboxArtifact.filename}
                </p>
                {lightboxArtifact.model && (
                  <p className="truncate font-mono text-[10px] text-slate-400">
                    {lightboxArtifact.model}
                  </p>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <a
                  href={lightboxArtifact.data_url}
                  download={lightboxArtifact.filename}
                  className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-emerald-500"
                >
                  <Download className="h-3.5 w-3.5" />
                  Download
                </a>
                <button
                  type="button"
                  onClick={() => setLightboxArtifact(null)}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 transition-colors hover:bg-slate-800"
                >
                  <X className="h-3.5 w-3.5" />
                  Close
                </button>
              </div>
            </div>
            <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-black/40 p-4">
              <img
                src={lightboxArtifact.data_url}
                alt={lightboxArtifact.filename}
                className="max-h-[75vh] max-w-full rounded object-contain"
              />
            </div>
          </div>
        </div>
      )}
    </>
  );
}
