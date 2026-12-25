"use client";

import {
  CheckCircle2,
  Database,
  FileText,
  FolderPlus,
  Loader2,
  LogIn,
  Pencil,
  Search,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import Link from "next/link";
import { type DragEvent, type FormEvent, useCallback, useEffect, useRef, useState } from "react";

import { ConfirmModal } from "@/components/ui/ConfirmModal";
import {
  getStoredToken,
  type KnowledgeCollectionRecord,
  type RagSearchHitRecord,
  searchKnowledgeBase,
} from "@/lib/api";
import {
  COLLECTION_COLORS,
  type CollectionColor,
  getCollectionColorMeta,
} from "@/lib/uiConstants";
import { useKnowledgeStore } from "@/stores/knowledgeStore";

const MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024; // 10 MB
const ACCEPTED_EXTENSIONS = [".pdf", ".txt", ".md"];

function getStatusBadgeClass(status: string): string {
  if (status === "indexed") {
    return "border-emerald-500/30 bg-emerald-500/15 text-emerald-300";
  }
  if (status === "indexed_fts") {
    return "border-sky-500/30 bg-sky-500/15 text-sky-300";
  }
  if (status === "parsed") {
    return "border-amber-500/30 bg-amber-500/15 text-amber-300";
  }
  return "border-slate-700 bg-slate-800 text-slate-300";
}

function isAcceptedFile(filename: string): boolean {
  const lower = filename.toLowerCase();
  return ACCEPTED_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

type FilterMode =
  | { type: "all" }
  | { type: "uncategorized" }
  | { type: "collection"; id: string };

export default function KnowledgeBasePage() {
  const collections = useKnowledgeStore((s) => s.collections);
  const documents = useKnowledgeStore((s) => s.documents);
  const loadingCollections = useKnowledgeStore((s) => s.loadingCollections);
  const loadingDocuments = useKnowledgeStore((s) => s.loadingDocuments);
  const storeError = useKnowledgeStore((s) => s.error);
  const fetchCollections = useKnowledgeStore((s) => s.fetchCollections);
  const fetchDocuments = useKnowledgeStore((s) => s.fetchDocuments);
  const createCollection = useKnowledgeStore((s) => s.createCollection);
  const updateCollection = useKnowledgeStore((s) => s.updateCollection);
  const deleteCollection = useKnowledgeStore((s) => s.deleteCollection);
  const uploadDocument = useKnowledgeStore((s) => s.uploadDocument);
  const moveDocument = useKnowledgeStore((s) => s.moveDocument);
  const deleteDocument = useKnowledgeStore((s) => s.deleteDocument);

  const [authChecked, setAuthChecked] = useState(false);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [filter, setFilter] = useState<FilterMode>({ type: "all" });
  const [allDocsCount, setAllDocsCount] = useState<number | null>(null);

  // Confirm modal state
  const [pendingDelete, setPendingDelete] = useState<
    | { kind: "collection"; col: KnowledgeCollectionRecord }
    | { kind: "document"; id: string; filename: string }
    | null
  >(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleteModalError, setDeleteModalError] = useState<string | null>(null);

  // Collection form state (create / edit)
  const [formOpen, setFormOpen] = useState(false);
  const [editingCollection, setEditingCollection] = useState<KnowledgeCollectionRecord | null>(
    null,
  );
  const [colName, setColName] = useState("");
  const [colDescription, setColDescription] = useState("");
  const [colColor, setColColor] = useState<CollectionColor>("sky");
  const [savingCollection, setSavingCollection] = useState(false);
  const [collectionError, setCollectionError] = useState<string | null>(null);

  // Upload state
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [uploadTargetCollectionId, setUploadTargetCollectionId] = useState<string>("");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadSuccess, setUploadSuccess] = useState<string | null>(null);
  const [movingDocId, setMovingDocId] = useState<string | null>(null);
  const [deletingDocId, setDeletingDocId] = useState<string | null>(null);

  // RAG Search Tester state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchTopK, setSearchTopK] = useState(5);
  const [searchCollectionIds, setSearchCollectionIds] = useState<string[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResults, setSearchResults] = useState<RagSearchHitRecord[] | null>(null);

  useEffect(() => {
    const authed = Boolean(getStoredToken());
    setIsAuthenticated(authed);
    setAuthChecked(true);
  }, []);

  const loadDocumentsForFilter = useCallback(
    async (nextFilter: FilterMode) => {
      if (nextFilter.type === "uncategorized") {
        await fetchDocuments({ uncategorized: true });
      } else if (nextFilter.type === "collection") {
        await fetchDocuments({ collection_id: nextFilter.id });
      } else {
        await fetchDocuments();
      }
    },
    [fetchDocuments],
  );

  useEffect(() => {
    if (!authChecked || !isAuthenticated) return;
    void fetchCollections();
    void loadDocumentsForFilter(filter);
  }, [authChecked, isAuthenticated, fetchCollections, loadDocumentsForFilter, filter]);

  useEffect(() => {
    if (filter.type === "collection") {
      setUploadTargetCollectionId(filter.id);
    } else {
      setUploadTargetCollectionId("");
    }
  }, [filter]);

  useEffect(() => {
    if (filter.type === "all" && !loadingDocuments) {
      setAllDocsCount(documents.length);
    }
  }, [filter.type, loadingDocuments, documents.length]);

  function openCreateForm() {
    setEditingCollection(null);
    setColName("");
    setColDescription("");
    setColColor("sky");
    setCollectionError(null);
    setFormOpen(true);
  }

  function openEditForm(col: KnowledgeCollectionRecord) {
    setEditingCollection(col);
    setColName(col.name);
    setColDescription(col.description ?? "");
    const matched = COLLECTION_COLORS.find((c) => c.id === col.color);
    setColColor(matched ? matched.id : "sky");
    setCollectionError(null);
    setFormOpen(true);
  }

  async function handleSubmitCollection(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmedName = colName.trim();
    if (!trimmedName) {
      setCollectionError("Collection name is required.");
      return;
    }

    setSavingCollection(true);
    setCollectionError(null);
    try {
      if (editingCollection) {
        await updateCollection(editingCollection.id, {
          name: trimmedName,
          description: colDescription.trim() ? colDescription.trim() : null,
          color: colColor,
        });
      } else {
        const created = await createCollection({
          name: trimmedName,
          description: colDescription.trim() ? colDescription.trim() : null,
          color: colColor,
        });
        setFilter({ type: "collection", id: created.id });
      }
      setFormOpen(false);
      setEditingCollection(null);
    } catch (err) {
      setCollectionError(err instanceof Error ? err.message : "Failed to save collection.");
    } finally {
      setSavingCollection(false);
    }
  }

  function handleDeleteCollection(col: KnowledgeCollectionRecord) {
    setDeleteModalError(null);
    setPendingDelete({ kind: "collection", col });
  }

  async function handleConfirmDelete() {
    if (!pendingDelete) return;
    setConfirmingDelete(true);
    setDeleteModalError(null);
    try {
      if (pendingDelete.kind === "collection") {
        const col = pendingDelete.col;
        await deleteCollection(col.id);
        setSearchCollectionIds((prev) => prev.filter((id) => id !== col.id));
        setUploadTargetCollectionId((prev) => (prev === col.id ? "" : prev));
        if (filter.type === "collection" && filter.id === col.id) {
          setFilter({ type: "all" });
        } else {
          await loadDocumentsForFilter(filter);
        }
      } else {
        setDeletingDocId(pendingDelete.id);
        setUploadError(null);
        await deleteDocument(pendingDelete.id);
        if (filter.type !== "all") {
          setAllDocsCount((prev) => (prev !== null ? Math.max(0, prev - 1) : prev));
        }
      }
      setPendingDelete(null);
    } catch (err) {
      setDeleteModalError(
        err instanceof Error
          ? err.message
          : pendingDelete.kind === "collection"
            ? "Failed to delete collection."
            : "Failed to delete document.",
      );
    } finally {
      setConfirmingDelete(false);
      setDeletingDocId(null);
    }
  }

  async function handleUploadFile(file: File) {
    setUploadError(null);
    setUploadSuccess(null);

    if (!isAcceptedFile(file.name)) {
      setUploadError("Only .pdf, .txt, and .md files are supported.");
      return;
    }
    if (file.size > MAX_FILE_SIZE_BYTES) {
      setUploadError(
        `File "${file.name}" exceeds the 10 MB limit (${(file.size / (1024 * 1024)).toFixed(1)} MB).`,
      );
      return;
    }

    setUploading(true);
    try {
      const created = await uploadDocument({
        file,
        collection_id: uploadTargetCollectionId || null,
      });
      setUploadSuccess(`Uploaded "${created.filename}" (${created.chunk_count} chunks, ${created.status}).`);
      if (filter.type !== "all") {
        setAllDocsCount((prev) => (prev !== null ? prev + 1 : prev));
      }
      await loadDocumentsForFilter(filter);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setIsDragging(false);
    const file = e.dataTransfer.files?.[0];
    if (file) {
      void handleUploadFile(file);
    }
  }

  async function handleMoveDocument(docId: string, nextCollectionId: string) {
    setMovingDocId(docId);
    setUploadError(null);
    try {
      await moveDocument(docId, nextCollectionId || null);
      await loadDocumentsForFilter(filter);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Failed to move document.");
    } finally {
      setMovingDocId(null);
    }
  }

  function handleDeleteDocument(docId: string, filename: string) {
    setDeleteModalError(null);
    setPendingDelete({ kind: "document", id: docId, filename });
  }

  function toggleSearchCollection(colId: string) {
    setSearchCollectionIds((prev) =>
      prev.includes(colId) ? prev.filter((id) => id !== colId) : [...prev, colId],
    );
  }

  async function handleSearch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmed = searchQuery.trim();
    if (!trimmed) {
      setSearchError("Enter a search query to test RAG retrieval.");
      return;
    }

    setSearching(true);
    setSearchError(null);
    try {
      const hits = await searchKnowledgeBase({
        query: trimmed,
        top_k: Math.max(1, Math.min(20, Math.round(searchTopK || 5))),
        ...(searchCollectionIds.length > 0 ? { collection_ids: searchCollectionIds } : {}),
      });
      setSearchResults(hits);
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : "RAG search failed.");
    } finally {
      setSearching(false);
    }
  }

  const totalDocsCount = collections.reduce((sum, c) => sum + c.document_count, 0);

  if (!authChecked) {
    return (
      <div className="mx-auto flex w-full max-w-7xl items-center justify-center px-6 py-20 text-xs text-slate-400">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-sky-400" />
        Loading Knowledge Base...
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="mx-auto w-full max-w-7xl px-6 py-16">
        <div className="mx-auto max-w-md rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center">
          <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl border border-sky-500/30 bg-sky-500/10">
            <Database className="h-6 w-6 text-sky-400" />
          </div>
          <h1 className="text-lg font-bold text-white">Knowledge Base</h1>
          <p className="mt-2 text-xs leading-relaxed text-slate-400">
            Sign in to organize documents into collections, manage pgvector indexing, and authorize
            agent access across your workspace.
          </p>
          <Link
            href="/auth"
            className="mt-6 inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-sky-500"
          >
            <LogIn className="h-4 w-4" />
            Sign In to Continue
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-7xl px-6 py-6">
      <div className="mb-6 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-sky-500/30 bg-sky-500/10">
            <Database className="h-5 w-5 text-sky-400" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-white">Knowledge Base</h1>
            <p className="text-xs text-slate-400">
              Organize workspace documents into collections and control which agents can retrieve
              them.
            </p>
          </div>
        </div>
      </div>

      {storeError && (
        <div className="mb-4 rounded-lg border border-rose-500/40 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-300">
          {storeError}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left Column — Collections */}
        <aside className="space-y-4 lg:col-span-3">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Collections
              </h2>
              <button
                type="button"
                onClick={openCreateForm}
                className="inline-flex items-center gap-1 rounded-md bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-sky-500"
              >
                <FolderPlus className="h-3.5 w-3.5" />
                New Collection
              </button>
            </div>

            {collectionError && (
              <div className="mb-3 rounded border border-rose-500/40 bg-rose-950/50 px-2.5 py-1.5 text-[11px] text-rose-300">
                {collectionError}
              </div>
            )}

            {formOpen && (
              <form
                onSubmit={(e) => void handleSubmitCollection(e)}
                className="mb-3 space-y-2.5 rounded-lg border border-slate-700 bg-slate-950/90 p-3 text-xs"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-slate-100">
                    {editingCollection ? "Edit Collection" : "New Collection"}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setFormOpen(false);
                      setEditingCollection(null);
                      setCollectionError(null);
                    }}
                    className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>

                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">Name</label>
                  <input
                    type="text"
                    required
                    value={colName}
                    onChange={(e) => setColName(e.target.value)}
                    placeholder="e.g. HR Policies"
                    className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">
                    Description (optional)
                  </label>
                  <input
                    type="text"
                    value={colDescription}
                    onChange={(e) => setColDescription(e.target.value)}
                    placeholder="What documents belong here?"
                    className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1.5 block text-[11px] text-slate-400">Color</label>
                  <div className="flex items-center gap-2">
                    {COLLECTION_COLORS.map((c) => (
                      <button
                        key={c.id}
                        type="button"
                        onClick={() => setColColor(c.id)}
                        title={c.label}
                        aria-label={c.label}
                        className={`h-5 w-5 rounded-full transition ${c.swatch} ${
                          colColor === c.id
                            ? "ring-2 ring-white ring-offset-2 ring-offset-slate-950"
                            : "opacity-65 hover:opacity-100"
                        }`}
                      />
                    ))}
                  </div>
                </div>

                <div className="flex items-center gap-2 pt-1">
                  <button
                    type="submit"
                    disabled={savingCollection}
                    className="flex-1 rounded bg-sky-600 px-2.5 py-1.5 text-[11px] font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
                  >
                    {savingCollection
                      ? "Saving..."
                      : editingCollection
                        ? "Update"
                        : "Create"}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setFormOpen(false);
                      setEditingCollection(null);
                    }}
                    className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] text-slate-300 hover:bg-slate-800"
                  >
                    Cancel
                  </button>
                </div>
              </form>
            )}

            <div className="space-y-1 text-xs">
              <button
                type="button"
                onClick={() => setFilter({ type: "all" })}
                className={`flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left transition ${
                  filter.type === "all"
                    ? "bg-sky-500/15 font-medium text-sky-300 ring-1 ring-sky-500/40"
                    : "text-slate-300 hover:bg-slate-800/70"
                }`}
              >
                <span>All Documents</span>
                <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                  {allDocsCount ?? totalDocsCount}
                </span>
              </button>

              <button
                type="button"
                onClick={() => setFilter({ type: "uncategorized" })}
                className={`flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left transition ${
                  filter.type === "uncategorized"
                    ? "bg-sky-500/15 font-medium text-sky-300 ring-1 ring-sky-500/40"
                    : "text-slate-300 hover:bg-slate-800/70"
                }`}
              >
                <span>Uncategorized</span>
                {filter.type === "uncategorized" && (
                  <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                    {documents.length}
                  </span>
                )}
              </button>

              <div className="my-2 border-t border-slate-800" />

              {loadingCollections && collections.length === 0 ? (
                <div className="flex items-center gap-2 px-2.5 py-3 text-slate-500">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Loading collections...
                </div>
              ) : collections.length === 0 ? (
                <p className="px-2.5 py-2 text-[11px] text-slate-500">
                  No collections yet. Create one to group documents and scope agent access.
                </p>
              ) : (
                collections.map((col) => {
                  const colorMeta = getCollectionColorMeta(col.color);
                  const isActive = filter.type === "collection" && filter.id === col.id;
                  return (
                    <div
                      key={col.id}
                      className={`group flex items-center justify-between rounded-lg px-2.5 py-2 transition ${
                        isActive
                          ? "bg-sky-500/15 text-sky-200 ring-1 ring-sky-500/40"
                          : "text-slate-300 hover:bg-slate-800/70"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => setFilter({ type: "collection", id: col.id })}
                        className="flex min-w-0 flex-1 items-center gap-2 text-left"
                        title={col.description ?? col.name}
                      >
                        <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${colorMeta.dot}`} />
                        <span className="truncate font-medium">{col.name}</span>
                      </button>

                      <div className="ml-2 flex shrink-0 items-center gap-1">
                        <button
                          type="button"
                          onClick={() => openEditForm(col)}
                          title="Edit collection"
                          aria-label={`Edit ${col.name}`}
                          className="rounded p-1 text-slate-400 opacity-0 transition hover:bg-slate-700 hover:text-sky-300 focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100"
                        >
                          <Pencil className="h-3 w-3" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteCollection(col)}
                          title="Delete collection"
                          aria-label={`Delete ${col.name}`}
                          className="rounded p-1 text-slate-400 opacity-0 transition hover:bg-rose-950/70 hover:text-rose-300 focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100"
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                        <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                          {col.document_count}
                        </span>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </aside>

        {/* Main Column — Upload, Documents & Live RAG Search Tester */}
        <div className="space-y-6 lg:col-span-9">
          {/* Upload Zone */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-white">Upload Document</h2>
                <p className="text-[11px] text-slate-400">
                  Accepts `.pdf`, `.txt`, `.md` files up to 10 MB.
                </p>
              </div>
              <div className="flex items-center gap-2 text-xs">
                <label htmlFor="upload-target-collection" className="text-slate-400">
                  Target collection:
                </label>
                <select
                  id="upload-target-collection"
                  value={uploadTargetCollectionId}
                  onChange={(e) => setUploadTargetCollectionId(e.target.value)}
                  className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100 focus:border-sky-500 focus:outline-none"
                >
                  <option value="">Uncategorized</option>
                  {collections.map((col) => (
                    <option key={col.id} value={col.id}>
                      {col.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {uploadError && (
              <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-950/50 px-3 py-2 text-xs text-rose-300">
                {uploadError}
              </div>
            )}

            {uploadSuccess && (
              <div className="mb-3 flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>{uploadSuccess}</span>
              </div>
            )}

            <div
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={handleDrop}
              onClick={() => {
                if (!uploading) fileInputRef.current?.click();
              }}
              className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-8 text-center transition ${
                isDragging
                  ? "border-sky-400 bg-sky-500/10"
                  : "border-slate-700 bg-slate-950/60 hover:border-sky-500/60 hover:bg-slate-950"
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf,.txt,.md"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void handleUploadFile(file);
                }}
              />
              {uploading ? (
                <>
                  <Loader2 className="h-7 w-7 animate-spin text-sky-400" />
                  <p className="mt-2 text-xs font-medium text-sky-300">
                    Uploading & indexing document...
                  </p>
                </>
              ) : (
                <>
                  <UploadCloud className="h-7 w-7 text-slate-400" />
                  <p className="mt-2 text-xs font-medium text-slate-200">
                    Drag & drop a file here, or <span className="text-sky-400">browse</span>
                  </p>
                  <p className="mt-1 text-[11px] text-slate-500">
                    Supported formats: PDF, TXT, Markdown (max 10 MB)
                  </p>
                </>
              )}
            </div>
          </section>

          {/* Documents List */}
          <section className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
            <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
              <h2 className="text-sm font-semibold text-white">
                {filter.type === "all"
                  ? "All Documents"
                  : filter.type === "uncategorized"
                    ? "Uncategorized Documents"
                    : (collections.find((c) => c.id === filter.id)?.name ?? "Collection")}
              </h2>
              <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-[11px] text-slate-300">
                {documents.length} document{documents.length === 1 ? "" : "s"}
              </span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 bg-slate-950/80 text-slate-400">
                  <tr>
                    <th className="px-5 py-3 font-medium">Filename</th>
                    <th className="px-4 py-3 font-medium">Collection</th>
                    <th className="px-4 py-3 font-medium">Chunks</th>
                    <th className="px-4 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 text-right font-medium">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {loadingDocuments ? (
                    <tr>
                      <td colSpan={5} className="px-5 py-10 text-center text-slate-500">
                        <Loader2 className="mr-2 inline h-4 w-4 animate-spin text-sky-400" />
                        Loading documents...
                      </td>
                    </tr>
                  ) : documents.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-5 py-10 text-center text-slate-500">
                        No documents found in this view. Upload a file above to get started.
                      </td>
                    </tr>
                  ) : (
                    documents.map((doc) => (
                      <tr key={doc.id} className="hover:bg-slate-800/40">
                        <td className="px-5 py-3">
                          <div className="flex items-center gap-2 text-slate-100">
                            <FileText className="h-4 w-4 shrink-0 text-sky-400" />
                            <span className="truncate font-medium">{doc.filename}</span>
                          </div>
                        </td>
                        <td className="px-4 py-3">
                          <select
                            value={doc.collection_id ?? ""}
                            disabled={movingDocId === doc.id}
                            onChange={(e) => void handleMoveDocument(doc.id, e.target.value)}
                            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 focus:border-sky-500 focus:outline-none disabled:opacity-50"
                          >
                            <option value="">Uncategorized</option>
                            {collections.map((col) => (
                              <option key={col.id} value={col.id}>
                                {col.name}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-300">{doc.chunk_count}</td>
                        <td className="px-4 py-3">
                          <span
                            className={`inline-flex rounded-full border px-2 py-0.5 text-[10px] font-semibold ${getStatusBadgeClass(doc.status)}`}
                          >
                            {doc.status}
                          </span>
                        </td>
                        <td className="px-5 py-3 text-right">
                          <button
                            type="button"
                            disabled={deletingDocId === doc.id}
                            onClick={() => handleDeleteDocument(doc.id, doc.filename)}
                            title="Delete document"
                            className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-950/30 px-2 py-1 text-[11px] text-rose-300 transition hover:bg-rose-900/50 disabled:opacity-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            Delete
                          </button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* Live RAG Search Tester Panel */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
            <div className="mb-3 flex items-center gap-2">
              <Search className="h-4 w-4 text-sky-400" />
              <h2 className="text-sm font-semibold text-white">Live RAG Search Tester</h2>
            </div>

            <form onSubmit={(e) => void handleSearch(e)} className="space-y-3">
              <div className="flex flex-wrap gap-2">
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Ask a question to test retrieval across your indexed documents..."
                  className="min-w-[240px] flex-1 rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                />
                <div className="flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-950 px-2.5 text-xs">
                  <span className="text-slate-400">top_k</span>
                  <input
                    type="number"
                    min={1}
                    max={20}
                    value={searchTopK}
                    onChange={(e) => setSearchTopK(Number(e.target.value))}
                    className="w-12 bg-transparent py-1.5 text-center font-mono text-slate-100 focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={searching}
                  className="inline-flex items-center gap-1.5 rounded-md bg-sky-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
                >
                  {searching ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Search className="h-3.5 w-3.5" />
                  )}
                  Search
                </button>
              </div>

              {collections.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="mr-1 text-slate-400">Filter collections:</span>
                  {collections.map((col) => {
                    const active = searchCollectionIds.includes(col.id);
                    const colorMeta = getCollectionColorMeta(col.color);
                    return (
                      <button
                        key={col.id}
                        type="button"
                        onClick={() => toggleSearchCollection(col.id)}
                        className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition ${
                          active
                            ? colorMeta.activePill
                            : "border-slate-700 bg-slate-950 text-slate-400 hover:border-slate-600 hover:text-slate-200"
                        }`}
                      >
                        <span className={`h-2 w-2 rounded-full ${colorMeta.dot}`} />
                        {col.name}
                      </button>
                    );
                  })}
                  {searchCollectionIds.length === 0 && (
                    <span className="ml-1 text-[10px] text-slate-500">
                      (All workspace documents)
                    </span>
                  )}
                </div>
              )}
            </form>

            {searchError && (
              <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-950/50 px-3 py-2 text-xs text-rose-300">
                {searchError}
              </div>
            )}

            {searchResults !== null && (
              <div className="mt-4 space-y-2.5">
                {searchResults.length === 0 ? (
                  <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-4 py-6 text-center text-xs text-slate-500">
                    No matching chunks found for this query.
                  </div>
                ) : (
                  searchResults.map((hit, idx) => {
                    const col = collections.find((c) => c.id === hit.collection_id);
                    const colorMeta = getCollectionColorMeta(col?.color);
                    return (
                      <div
                        key={`${hit.document_id}-${hit.chunk_index}-${idx}`}
                        className="rounded-lg border border-slate-800 bg-slate-950/80 p-3.5 text-xs"
                      >
                        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <FileText className="h-3.5 w-3.5 text-sky-400" />
                            <span className="font-semibold text-slate-100">{hit.filename}</span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                              chunk #{hit.chunk_index}
                            </span>
                            {col ? (
                              <span
                                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium ${colorMeta.badge}`}
                              >
                                <span className={`h-1.5 w-1.5 rounded-full ${colorMeta.dot}`} />
                                {col.name}
                              </span>
                            ) : (
                              <span className="rounded-full border border-slate-700 bg-slate-800/70 px-2 py-0.5 text-[10px] text-slate-400">
                                Uncategorized
                              </span>
                            )}
                          </div>
                          <span className="font-mono text-[11px] text-emerald-400">
                            score: {hit.score.toFixed(4)}
                          </span>
                        </div>
                        <p className="whitespace-pre-wrap leading-relaxed text-slate-300">
                          {hit.content}
                        </p>
                      </div>
                    );
                  })
                )}
              </div>
            )}
          </section>
        </div>
      </div>

      <ConfirmModal
        open={pendingDelete !== null}
        title={
          pendingDelete?.kind === "collection"
            ? "Delete Collection"
            : "Delete Document"
        }
        description={
          pendingDelete?.kind === "collection" ? (
            <>
              Delete collection{" "}
              <span className="font-semibold text-slate-200">
                &ldquo;{pendingDelete.col.name}&rdquo;
              </span>
              ? Documents inside will become uncategorized.
            </>
          ) : pendingDelete ? (
            <>
              Delete document{" "}
              <span className="font-semibold text-slate-200">
                &ldquo;{pendingDelete.filename}&rdquo;
              </span>
              ? This action cannot be undone.
            </>
          ) : null
        }
        confirmLabel={confirmingDelete ? "Deleting..." : "Delete"}
        variant="danger"
        busy={confirmingDelete}
        error={deleteModalError}
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => {
          if (!confirmingDelete) {
            setPendingDelete(null);
            setDeleteModalError(null);
          }
        }}
      />
    </div>
  );
}
