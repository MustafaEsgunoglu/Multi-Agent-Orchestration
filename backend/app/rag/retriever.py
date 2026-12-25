"""API-based LiteLLM embeddings and tenant-scoped hybrid pgvector + FTS retriever."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DocumentChunk, KnowledgeDocument

logger = logging.getLogger(__name__)

RRF_K = 60
MAX_QUERY_TOKENS = 8
EMBEDDING_BATCH_SIZE = 64


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    document_id: UUID
    filename: str
    chunk_index: int
    content: str
    score: float
    collection_id: UUID | None = None


class EmbeddingClient(Protocol):
    async def aembed(
        self,
        texts: list[str],
        *,
        model: str = "text-embedding-3-small",
        api_key: str | None = None,
        dimensions: int | None = None,
    ) -> list[list[float]]: ...


class LiteLLMEmbeddingClient:
    """In-process API embedding client via LiteLLM (no local ML models)."""

    async def aembed(
        self,
        texts: list[str],
        *,
        model: str = "text-embedding-3-small",
        api_key: str | None = None,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []

        import litellm

        results: list[list[float]] = []
        for i in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            batch = texts[i : i + EMBEDDING_BATCH_SIZE]
            kwargs: dict[str, Any] = {"model": model, "input": batch}
            if api_key:
                kwargs["api_key"] = api_key
            if dimensions is not None:
                kwargs["dimensions"] = dimensions
            response = await litellm.aembedding(**kwargs)
            results.extend(list(item["embedding"]) for item in response.data)
        return results


def _tokenize_query(query: str) -> list[str]:
    seen: set[str] = set()
    tokens: list[str] = []
    for raw in re.findall(r"\w+", query.lower()):
        if raw and raw not in seen:
            seen.add(raw)
            tokens.append(raw)
            if len(tokens) >= MAX_QUERY_TOKENS:
                break
    return tokens


async def retrieve_similar_chunks(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    query_embedding: list[float],
    top_k: int = 5,
    collection_ids: list[UUID] | None = None,
    embedding_model: str | None = None,
) -> list[RetrievedChunk]:
    """Query pgvector cosine similarity strictly scoped to tenant_id + workspace_id."""
    distance_expr = DocumentChunk.embedding.cosine_distance(query_embedding).label("distance")
    filters: list[Any] = [
        DocumentChunk.tenant_id == tenant_id,
        DocumentChunk.workspace_id == workspace_id,
        DocumentChunk.embedding.is_not(None),
    ]
    if collection_ids:
        filters.append(KnowledgeDocument.collection_id.in_(collection_ids))
    if embedding_model is not None:
        filters.append(DocumentChunk.embedding_model == embedding_model)

    stmt = (
        select(
            DocumentChunk.document_id,
            KnowledgeDocument.filename,
            KnowledgeDocument.collection_id,
            DocumentChunk.chunk_index,
            DocumentChunk.content,
            distance_expr,
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == DocumentChunk.document_id)
        .where(*filters)
        .order_by(distance_expr.asc())
        .limit(top_k)
    )
    rows = (await db.execute(stmt)).all()
    return [
        RetrievedChunk(
            document_id=row.document_id,
            filename=row.filename,
            chunk_index=row.chunk_index,
            content=row.content,
            score=round(max(0.0, 1.0 - float(row.distance)), 6),
            collection_id=row.collection_id,
        )
        for row in rows
    ]


async def hybrid_retrieve_chunks(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    query: str,
    top_k: int = 5,
    collection_ids: list[UUID] | None = None,
    api_key: str | None = None,
    embedding_model: str | None = None,
    embedding_dimensions: int | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> list[RetrievedChunk]:
    """Hybrid pgvector + PostgreSQL FTS/ILIKE retrieval with strict collection pre-filtering."""
    clean_query = query.strip()
    if not clean_query or top_k <= 0:
        return []

    candidate_limit = max(top_k * 2, 10)
    vector_hits: list[RetrievedChunk] = []

    if embedding_model and (api_key or embedding_client is not None):
        client = embedding_client or LiteLLMEmbeddingClient()
        try:
            vectors = await client.aembed(
                [clean_query],
                model=embedding_model,
                api_key=api_key,
                dimensions=embedding_dimensions,
            )
            if vectors:
                vector_hits = await retrieve_similar_chunks(
                    db,
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    query_embedding=list(vectors[0]),
                    top_k=candidate_limit,
                    collection_ids=collection_ids,
                    embedding_model=embedding_model,
                )
        except Exception as exc:  # noqa: BLE001 - embedding failures fall back to FTS/ILIKE
            logger.warning(
                "Query embedding failed with model %s; falling back to FTS/ILIKE: %s",
                embedding_model,
                exc,
            )

    # Always run PostgreSQL FTS query strictly scoped to tenant/workspace/collections.
    base_filters: list[Any] = [
        DocumentChunk.tenant_id == tenant_id,
        DocumentChunk.workspace_id == workspace_id,
    ]
    if collection_ids:
        base_filters.append(KnowledgeDocument.collection_id.in_(collection_ids))

    ts_query = func.plainto_tsquery("simple", clean_query)
    fts_rank_expr = func.ts_rank(DocumentChunk.search_vector, ts_query).label("rank")
    fts_stmt = (
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            KnowledgeDocument.filename,
            KnowledgeDocument.collection_id,
            DocumentChunk.chunk_index,
            DocumentChunk.content,
            fts_rank_expr,
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == DocumentChunk.document_id)
        .where(
            *base_filters,
            DocumentChunk.search_vector.op("@@")(ts_query),
        )
        .order_by(fts_rank_expr.desc())
        .limit(candidate_limit)
    )
    fts_rows = (await db.execute(fts_stmt)).all()

    text_hits: list[RetrievedChunk] = []
    seen_chunk_ids: set[UUID] = set()
    for row in fts_rows:
        chunk_id = getattr(row, "id", None)
        if chunk_id is not None:
            seen_chunk_ids.add(chunk_id)
        text_hits.append(
            RetrievedChunk(
                document_id=row.document_id,
                filename=row.filename,
                chunk_index=row.chunk_index,
                content=row.content,
                score=round(max(0.0, float(row.rank or 0.0)), 6),
                collection_id=row.collection_id,
            )
        )

    # Safe ILIKE token fallback if FTS returned fewer than top_k hits.
    if len(fts_rows) < top_k:
        tokens = _tokenize_query(clean_query)
        if tokens:
            ilike_clauses = [DocumentChunk.content.ilike(f"%{tok}%") for tok in tokens]
            ilike_filters: list[Any] = [*base_filters, or_(*ilike_clauses)]
            if seen_chunk_ids:
                ilike_filters.append(DocumentChunk.id.not_in(seen_chunk_ids))

            ilike_stmt = (
                select(
                    DocumentChunk.id,
                    DocumentChunk.document_id,
                    KnowledgeDocument.filename,
                    KnowledgeDocument.collection_id,
                    DocumentChunk.chunk_index,
                    DocumentChunk.content,
                )
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentChunk.document_id)
                .where(*ilike_filters)
                .order_by(DocumentChunk.created_at.desc())
                .limit(candidate_limit - len(text_hits))
            )
            ilike_rows = (await db.execute(ilike_stmt)).all()

            ilike_scored: list[RetrievedChunk] = []
            for row in ilike_rows:
                haystack = (row.content or "").lower()
                token_hits = sum(1 for tok in tokens if tok in haystack)
                norm_score = token_hits / len(tokens)
                ilike_scored.append(
                    RetrievedChunk(
                        document_id=row.document_id,
                        filename=row.filename,
                        chunk_index=row.chunk_index,
                        content=row.content,
                        score=round(norm_score, 6),
                        collection_id=row.collection_id,
                    )
                )
            ilike_scored.sort(key=lambda c: c.score, reverse=True)
            text_hits.extend(ilike_scored)

    if vector_hits and text_hits:
        rrf_scores: dict[tuple[UUID, int], float] = {}
        chunks_by_key: dict[tuple[UUID, int], RetrievedChunk] = {}

        for rank, hit in enumerate(vector_hits, start=1):
            key = (hit.document_id, hit.chunk_index)
            chunks_by_key[key] = hit
            rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (RRF_K + rank)

        for rank, hit in enumerate(text_hits, start=1):
            key = (hit.document_id, hit.chunk_index)
            chunks_by_key.setdefault(key, hit)
            rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (RRF_K + rank)

        ranked_keys = sorted(rrf_scores, key=lambda k: rrf_scores[k], reverse=True)[:top_k]
        return [
            RetrievedChunk(
                document_id=chunks_by_key[k].document_id,
                filename=chunks_by_key[k].filename,
                chunk_index=chunks_by_key[k].chunk_index,
                content=chunks_by_key[k].content,
                score=round(rrf_scores[k], 6),
                collection_id=chunks_by_key[k].collection_id,
            )
            for k in ranked_keys
        ]

    if vector_hits:
        return vector_hits[:top_k]

    if not text_hits:
        return []

    max_score = max(h.score for h in text_hits)
    if max_score > 1.0:
        return [
            RetrievedChunk(
                document_id=h.document_id,
                filename=h.filename,
                chunk_index=h.chunk_index,
                content=h.content,
                score=round(h.score / max_score, 6),
                collection_id=h.collection_id,
            )
            for h in text_hits[:top_k]
        ]
    return text_hits[:top_k]
