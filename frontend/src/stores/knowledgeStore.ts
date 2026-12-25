"use client";

import { create } from "zustand";

import {
  createKnowledgeCollection,
  deleteKnowledgeCollection,
  deleteKnowledgeDocument,
  type KnowledgeCollectionRecord,
  type KnowledgeDocumentRecord,
  listKnowledgeCollections,
  listKnowledgeDocuments,
  updateKnowledgeCollection,
  updateKnowledgeDocument,
  uploadKnowledgeDocument,
} from "@/lib/api";

interface KnowledgeStoreState {
  collections: KnowledgeCollectionRecord[];
  documents: KnowledgeDocumentRecord[];
  loadingCollections: boolean;
  loadingDocuments: boolean;
  error: string | null;

  fetchCollections: () => Promise<void>;
  fetchDocuments: (params?: {
    collection_id?: string | null;
    uncategorized?: boolean;
  }) => Promise<void>;
  createCollection: (input: {
    name: string;
    description?: string | null;
    color?: string;
  }) => Promise<KnowledgeCollectionRecord>;
  updateCollection: (
    id: string,
    input: { name?: string; description?: string | null; color?: string },
  ) => Promise<KnowledgeCollectionRecord>;
  deleteCollection: (id: string) => Promise<void>;
  uploadDocument: (
    input: Parameters<typeof uploadKnowledgeDocument>[0],
  ) => Promise<KnowledgeDocumentRecord>;
  moveDocument: (id: string, collectionId: string | null) => Promise<KnowledgeDocumentRecord>;
  deleteDocument: (id: string) => Promise<void>;
  reset: () => void;
}

let documentsRequestSeq = 0;

export const useKnowledgeStore = create<KnowledgeStoreState>((set, get) => ({
  collections: [],
  documents: [],
  loadingCollections: false,
  loadingDocuments: false,
  error: null,

  fetchCollections: async () => {
    set({ loadingCollections: true, error: null });
    try {
      const collections = await listKnowledgeCollections();
      set({ collections, loadingCollections: false });
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load knowledge collections";
      set({ error: message, loadingCollections: false });
    }
  },

  fetchDocuments: async (params) => {
    const requestId = ++documentsRequestSeq;
    set({ loadingDocuments: true, error: null });
    try {
      const documents = await listKnowledgeDocuments(params);
      if (requestId !== documentsRequestSeq) return;
      set({ documents, loadingDocuments: false });
    } catch (err) {
      if (requestId !== documentsRequestSeq) return;
      const message = err instanceof Error ? err.message : "Failed to load knowledge documents";
      set({ error: message, loadingDocuments: false });
    }
  },

  createCollection: async (input) => {
    set({ error: null });
    try {
      const created = await createKnowledgeCollection(input);
      set((state) => ({
        collections: [...state.collections.filter((c) => c.id !== created.id), created].sort(
          (a, b) => a.name.localeCompare(b.name),
        ),
      }));
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to create knowledge collection";
      set({ error: message });
      throw err;
    }
  },

  updateCollection: async (id, input) => {
    set({ error: null });
    try {
      const updated = await updateKnowledgeCollection(id, input);
      set((state) => ({
        collections: state.collections
          .map((c) => (c.id === id ? updated : c))
          .sort((a, b) => a.name.localeCompare(b.name)),
      }));
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to update knowledge collection";
      set({ error: message });
      throw err;
    }
  },

  deleteCollection: async (id) => {
    set({ error: null });
    try {
      await deleteKnowledgeCollection(id);
      set((state) => ({
        collections: state.collections.filter((c) => c.id !== id),
        documents: state.documents.map((d) =>
          d.collection_id === id ? { ...d, collection_id: null } : d,
        ),
      }));
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete knowledge collection";
      set({ error: message });
      throw err;
    }
  },

  uploadDocument: async (input) => {
    set({ error: null });
    try {
      const created = await uploadKnowledgeDocument(input);
      set((state) => ({
        documents: [created, ...state.documents.filter((d) => d.id !== created.id)],
      }));
      await get().fetchCollections();
      return created;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to upload knowledge document";
      set({ error: message });
      throw err;
    }
  },

  moveDocument: async (id, collectionId) => {
    set({ error: null });
    try {
      const updated = await updateKnowledgeDocument(id, { collection_id: collectionId });
      set((state) => ({
        documents: state.documents.map((d) => (d.id === id ? updated : d)),
      }));
      await get().fetchCollections();
      return updated;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to move knowledge document";
      set({ error: message });
      throw err;
    }
  },

  deleteDocument: async (id) => {
    set({ error: null });
    try {
      await deleteKnowledgeDocument(id);
      set((state) => ({
        documents: state.documents.filter((d) => d.id !== id),
      }));
      await get().fetchCollections();
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to delete knowledge document";
      set({ error: message });
      throw err;
    }
  },

  reset: () => {
    documentsRequestSeq += 1;
    set({
      collections: [],
      documents: [],
      loadingCollections: false,
      loadingDocuments: false,
      error: null,
    });
  },
}));
