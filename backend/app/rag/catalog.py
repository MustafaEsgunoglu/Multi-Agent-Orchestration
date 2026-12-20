"""Persistent hybrid RAG catalog indexer & retriever for Workflows and NodePool."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import CryptoError, decrypt_secret
from app.core.tenant import TenantContext
from app.db.models import ApiKey, CatalogEntry, NodePool, Workflow
from app.rag.retriever import EmbeddingClient, LiteLLMEmbeddingClient

logger = logging.getLogger(__name__)

ENTITY_TYPE_WORKFLOW = "workflow"
ENTITY_TYPE_POOL_NODE = "pool_node"

OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
GOOGLE_EMBEDDING_MODEL = "gemini/gemini-embedding-001"
GOOGLE_EMBEDDING_DIMENSIONS = 1536

SMALL_CATALOG_WORKFLOW_THRESHOLD = 15
SMALL_CATALOG_NODE_THRESHOLD = 20

RRF_K = 60
MAX_SYSTEM_PROMPT_CHARS = 1500
MAX_NODE_SNIPPET_CHARS = 300
MAX_HTTP_TOOL_DESC_CHARS = 120
MAX_QUERY_TOKENS = 8


@dataclass(frozen=True, slots=True)
class CatalogMatch:
    entity_type: str
    entity_id: UUID
    title: str
    summary_text: str
    metadata: dict[str, Any]
    score: float


@dataclass(frozen=True, slots=True)
class CatalogSearchResult:
    workflows: list[CatalogMatch]
    pool_nodes: list[CatalogMatch]


def _compute_content_hash(summary_text: str) -> str:
    return hashlib.sha256(summary_text.encode("utf-8")).hexdigest()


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


def build_pool_node_summary(node: NodePool) -> str:
    """Build a deterministic rich text summary for a reusable NodePool entry."""
    cfg = dict(node.config or {})
    lines: list[str] = [
        f"Name: {node.name}",
        f"Type: {node.node_type}",
    ]

    label = cfg.get("label")
    if label and str(label).strip() and str(label).strip() != node.name:
        lines.append(f"Label: {label}")

    desc_parts: list[str] = []
    if node.description and node.description.strip():
        desc_parts.append(node.description.strip())
    cfg_desc = cfg.get("description")
    if cfg_desc and str(cfg_desc).strip() and str(cfg_desc).strip() not in desc_parts:
        desc_parts.append(str(cfg_desc).strip())
    if desc_parts:
        lines.append(f"Description: {' | '.join(desc_parts)}")

    tags = [str(t).strip() for t in (node.tags or []) if str(t).strip()]
    if tags:
        lines.append(f"Tags: {', '.join(tags)}")

    provider = cfg.get("provider")
    model = cfg.get("model")
    if provider or model:
        lines.append(f"Provider/Model: {provider or 'default'} / {model or 'default'}")

    if cfg.get("routing_strategy"):
        lines.append(f"Routing Strategy: {cfg['routing_strategy']}")

    system_prompt = cfg.get("system_prompt")
    if system_prompt:
        lines.append(f"System Prompt: {str(system_prompt)[:MAX_SYSTEM_PROMPT_CHARS]}")

    if "rag_enabled" in cfg or node.node_type == "agent":
        lines.append(
            f"RAG Settings: rag_enabled={bool(cfg.get('rag_enabled', False))}, "
            f"rag_top_k={cfg.get('rag_top_k', 5)}"
        )

    rag_collection_ids = cfg.get("rag_collection_ids") or []
    if rag_collection_ids:
        lines.append(
            f"Authorized RAG Collections: {len(rag_collection_ids)} scoped collection(s)"
        )

    tool_ids = cfg.get("tool_ids") or []
    if tool_ids:
        lines.append(f"Tool IDs: {', '.join(str(t) for t in tool_ids)}")

    mcp_server_ids = cfg.get("mcp_server_ids") or []
    if mcp_server_ids:
        lines.append(f"MCP Server IDs: {', '.join(str(m) for m in mcp_server_ids)}")

    openapi_tools = cfg.get("openapi_tools") or []
    if openapi_tools:
        openapi_strs: list[str] = []
        for entry in openapi_tools:
            if not isinstance(entry, dict):
                continue
            parts: list[str] = []
            if entry.get("spec_url"):
                parts.append(f"spec_url={entry['spec_url']}")
            allowed_ops = entry.get("allowed_operations") or []
            if allowed_ops:
                parts.append(f"allowed_operations=[{', '.join(str(op) for op in allowed_ops)}]")
            if entry.get("oauth_connection_id"):
                parts.append(f"oauth_connection_id={entry['oauth_connection_id']}")
            if parts:
                openapi_strs.append(", ".join(parts))
        if openapi_strs:
            lines.append(f"OpenAPI Tools: {'; '.join(openapi_strs)}")

    http_tools = cfg.get("http_tools") or []
    if http_tools:
        http_strs: list[str] = []
        for entry in http_tools:
            if not isinstance(entry, dict):
                continue
            parts = []
            if entry.get("name"):
                parts.append(f"name={entry['name']}")
            if entry.get("method"):
                parts.append(f"method={entry['method']}")
            if entry.get("url"):
                parts.append(f"url={entry['url']}")
            http_desc = entry.get("description")
            if http_desc:
                parts.append(f"description={str(http_desc)[:MAX_HTTP_TOOL_DESC_CHARS]}")
            if entry.get("oauth_connection_id"):
                parts.append(f"oauth_connection_id={entry['oauth_connection_id']}")
            if parts:
                http_strs.append(", ".join(parts))
        if http_strs:
            lines.append(f"HTTP Tools: {'; '.join(http_strs)}")

    if node.node_type == "tool" or any(
        k in cfg for k in ("tool_kind", "mcp_server_id", "openapi_spec_url", "operation_name")
    ):
        tool_parts = [
            f"tool_kind={cfg.get('tool_kind', 'mcp')}",
        ]
        if cfg.get("mcp_server_id"):
            tool_parts.append(f"mcp_server_id={cfg['mcp_server_id']}")
        if cfg.get("openapi_spec_url"):
            tool_parts.append(f"openapi_spec_url={cfg['openapi_spec_url']}")
        if cfg.get("operation_name"):
            tool_parts.append(f"operation_name={cfg['operation_name']}")
        if cfg.get("oauth_connection_id"):
            tool_parts.append(f"oauth_connection_id={cfg['oauth_connection_id']}")
        if cfg.get("static_params"):
            sorted_params = ", ".join(f"{k}={v}" for k, v in sorted(cfg["static_params"].items()))
            tool_parts.append(f"static_params=({sorted_params})")
        lines.append(f"Tool Settings: {', '.join(tool_parts)}")

    if node.node_type == "router" or "mode" in cfg or "routes" in cfg:
        routes = cfg.get("routes") or []
        route_strs = [
            f"{r.get('key', '')}: {r.get('description', '')}"
            for r in routes
            if isinstance(r, dict)
        ]
        lines.append(
            f"Router Settings: mode={cfg.get('mode', 'llm')}, routes=[{'; '.join(route_strs)}]"
        )

    if node.node_type == "human_approval" or any(
        k in cfg for k in ("prompt_message", "timeout_seconds", "allowed_actions")
    ):
        allowed = cfg.get("allowed_actions") or ["approve", "reject"]
        lines.append(
            "Approval Settings: "
            f"prompt_message={str(cfg.get('prompt_message', ''))[:MAX_SYSTEM_PROMPT_CHARS]}, "
            f"timeout_seconds={cfg.get('timeout_seconds', 86400)}, "
            f"allowed_actions=[{', '.join(str(a) for a in allowed)}]"
        )

    return "\n".join(lines)


def build_workflow_summary(workflow: Workflow) -> str:
    """Build a deterministic rich text summary for a Workflow definition."""
    definition = dict(workflow.definition or {})
    lines: list[str] = [f"Workflow: {workflow.name}"]
    if workflow.description and workflow.description.strip():
        lines.append(f"Description: {workflow.description.strip()}")

    nodes = definition.get("nodes") or []
    if nodes:
        lines.append("Nodes:")
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_id = node.get("id", "")
            node_type = node.get("type", "")
            data = node.get("data") or {}
            label = data.get("label") or node_id
            pool_node_id = node.get("pool_node_id")

            parts = [f"- [{node_id}] ({node_type}) {label}"]
            if pool_node_id:
                parts.append(f"pool_node_id={pool_node_id}")

            snippet = (
                data.get("system_prompt")
                or data.get("prompt_message")
                or data.get("description")
                or data.get("operation_name")
            )
            if snippet:
                parts.append(f"role={str(snippet).strip()[:MAX_NODE_SNIPPET_CHARS]}")
            elif data.get("tool_kind"):
                parts.append(f"tool_kind={data['tool_kind']}")
            elif data.get("mode"):
                parts.append(f"mode={data['mode']}")

            lines.append(" | ".join(parts))

    edges = definition.get("edges") or []
    if edges:
        lines.append("Edges:")
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source = edge.get("source", "")
            target = edge.get("target", "")
            condition = edge.get("condition")
            if condition:
                lines.append(f"- {source} -> {target} ({condition})")
            else:
                lines.append(f"- {source} -> {target}")

    return "\n".join(lines)


async def resolve_embedding_config(
    db: AsyncSession,
    ctx: TenantContext,
) -> tuple[str, str | None, int | None] | None:
    """Resolve workspace or env embedding model, API key, and optional dimensions."""
    stmt = (
        select(ApiKey)
        .where(
            ApiKey.tenant_id == ctx.tenant_id,
            ApiKey.workspace_id == ctx.workspace_id,
            ApiKey.provider.in_(("openai", "google")),
        )
        .order_by(ApiKey.created_at.desc())
    )
    keys = list((await db.execute(stmt)).scalars().all())

    for provider in ("openai", "google"):
        for key_rec in keys:
            if key_rec.provider != provider:
                continue
            try:
                plain = decrypt_secret(key_rec.encrypted_key, aad=str(ctx.tenant_id))
            except CryptoError as exc:
                logger.warning(
                    "Failed to decrypt workspace %s API key %s: %s",
                    provider,
                    getattr(key_rec, "id", "unknown"),
                    exc,
                )
                continue
            if provider == "openai":
                return (OPENAI_EMBEDDING_MODEL, plain, None)
            return (GOOGLE_EMBEDDING_MODEL, plain, GOOGLE_EMBEDDING_DIMENSIONS)

    settings = get_settings()
    if settings.openai_api_key:
        return (OPENAI_EMBEDDING_MODEL, settings.openai_api_key, None)
    return None


def _pool_node_metadata(node: NodePool) -> dict[str, Any]:
    cfg = dict(node.config or {})
    meta: dict[str, Any] = {
        "node_type": node.node_type,
        "tags": list(node.tags or []),
        "version": node.version,
    }
    for key in ("provider", "model", "rag_enabled", "rag_top_k", "tool_kind", "mode"):
        if key in cfg:
            meta[key] = cfg[key]
    return meta


def _workflow_metadata(workflow: Workflow) -> dict[str, Any]:
    definition = dict(workflow.definition or {})
    nodes = [n for n in (definition.get("nodes") or []) if isinstance(n, dict)]
    return {
        "version": workflow.version,
        "is_active": workflow.is_active,
        "node_count": len(nodes),
        "node_types": sorted({str(n["type"]) for n in nodes if n.get("type")}),
    }


async def _upsert_catalog_entry(
    db: AsyncSession,
    ctx: TenantContext,
    *,
    entity_type: str,
    entity_id: UUID,
    title: str,
    summary_text: str,
    metadata_json: dict[str, Any],
    embedding_client: EmbeddingClient | None = None,
    existing: CatalogEntry | None = None,
    lookup_existing: bool = True,
    emb_config: tuple[str, str | None, int | None] | None = None,
    resolve_emb: bool = True,
) -> CatalogEntry:
    clean_title = (title or "Untitled").strip()[:160] or "Untitled"
    content_hash = _compute_content_hash(summary_text)

    if lookup_existing and existing is None:
        existing_stmt = select(CatalogEntry).where(
            CatalogEntry.tenant_id == ctx.tenant_id,
            CatalogEntry.workspace_id == ctx.workspace_id,
            CatalogEntry.entity_type == entity_type,
            CatalogEntry.entity_id == entity_id,
        )
        existing = (await db.execute(existing_stmt)).scalars().first()

    if resolve_emb:
        emb_config = await resolve_embedding_config(db, ctx)

    embedding: list[float] | None
    embedding_model: str | None

    if emb_config is None:
        if existing is not None and existing.content_hash == content_hash:
            embedding = existing.embedding
            embedding_model = existing.embedding_model
        else:
            embedding = None
            embedding_model = None
    else:
        emb_model, api_key, dimensions = emb_config
        needs_embed = (
            existing is None
            or existing.content_hash != content_hash
            or existing.embedding is None
            or existing.embedding_model != emb_model
        )
        if needs_embed:
            client = embedding_client or LiteLLMEmbeddingClient()
            try:
                vectors = await client.aembed(
                    [summary_text],
                    model=emb_model,
                    api_key=api_key,
                    dimensions=dimensions,
                )
                embedding = list(vectors[0]) if vectors else None
                embedding_model = emb_model if embedding is not None else None
            except Exception as exc:  # noqa: BLE001 - embedding API failures must never block catalog saves
                logger.warning(
                    "Embedding failed for catalog %s/%s with model %s: %s",
                    entity_type,
                    entity_id,
                    emb_model,
                    exc,
                )
                embedding = None
                embedding_model = None
        else:
            embedding = existing.embedding
            embedding_model = existing.embedding_model

    search_vector_expr = func.to_tsvector("simple", f"{clean_title} {summary_text}")

    if existing is None:
        entry = CatalogEntry(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            entity_type=entity_type,
            entity_id=entity_id,
            title=clean_title,
            summary_text=summary_text,
            metadata_json=metadata_json,
            content_hash=content_hash,
            embedding=embedding,
            embedding_model=embedding_model,
            search_vector=search_vector_expr,
        )
        db.add(entry)
        await db.flush()
        return entry

    existing.title = clean_title
    existing.summary_text = summary_text
    existing.metadata_json = metadata_json
    existing.content_hash = content_hash
    existing.embedding = embedding
    existing.embedding_model = embedding_model
    existing.search_vector = search_vector_expr
    existing.updated_at = datetime.now(UTC)
    await db.flush()
    return existing


async def upsert_pool_node_catalog(
    db: AsyncSession,
    ctx: TenantContext,
    node: NodePool,
    *,
    embedding_client: EmbeddingClient | None = None,
) -> CatalogEntry:
    """Create or update the CatalogEntry for a NodePool record."""
    return await _upsert_catalog_entry(
        db,
        ctx,
        entity_type=ENTITY_TYPE_POOL_NODE,
        entity_id=node.id,
        title=node.name,
        summary_text=build_pool_node_summary(node),
        metadata_json=_pool_node_metadata(node),
        embedding_client=embedding_client,
    )


async def upsert_workflow_catalog(
    db: AsyncSession,
    ctx: TenantContext,
    workflow: Workflow,
    *,
    embedding_client: EmbeddingClient | None = None,
) -> CatalogEntry:
    """Create or update the CatalogEntry for a Workflow record."""
    return await _upsert_catalog_entry(
        db,
        ctx,
        entity_type=ENTITY_TYPE_WORKFLOW,
        entity_id=workflow.id,
        title=workflow.name,
        summary_text=build_workflow_summary(workflow),
        metadata_json=_workflow_metadata(workflow),
        embedding_client=embedding_client,
    )


async def delete_catalog_entry(
    db: AsyncSession,
    ctx: TenantContext,
    entity_type: str,
    entity_id: UUID,
) -> None:
    """Delete a CatalogEntry strictly scoped to tenant_id and workspace_id."""
    await db.execute(
        delete(CatalogEntry).where(
            CatalogEntry.tenant_id == ctx.tenant_id,
            CatalogEntry.workspace_id == ctx.workspace_id,
            CatalogEntry.entity_type == entity_type,
            CatalogEntry.entity_id == entity_id,
        )
    )
    await db.flush()


async def ensure_catalog_synced(
    db: AsyncSession,
    ctx: TenantContext,
    *,
    embedding_client: EmbeddingClient | None = None,
) -> int:
    """Backfill missing catalog entries and re-embed stale rows for a workspace."""
    workflows = list(
        (
            await db.execute(
                select(Workflow).where(
                    Workflow.tenant_id == ctx.tenant_id,
                    Workflow.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    pool_nodes = list(
        (
            await db.execute(
                select(NodePool).where(
                    NodePool.tenant_id == ctx.tenant_id,
                    NodePool.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    existing_entries = list(
        (
            await db.execute(
                select(CatalogEntry).where(
                    CatalogEntry.tenant_id == ctx.tenant_id,
                    CatalogEntry.workspace_id == ctx.workspace_id,
                )
            )
        )
        .scalars()
        .all()
    )
    entry_map = {(e.entity_type, e.entity_id): e for e in existing_entries}

    emb_config = await resolve_embedding_config(db, ctx)
    active_model = emb_config[0] if emb_config is not None else None
    synced = 0

    for wf in workflows:
        summary = build_workflow_summary(wf)
        content_hash = _compute_content_hash(summary)
        entry = entry_map.get((ENTITY_TYPE_WORKFLOW, wf.id))
        needs_sync = (
            entry is None
            or entry.content_hash != content_hash
            or (
                active_model is not None
                and (entry.embedding is None or entry.embedding_model != active_model)
            )
        )
        if needs_sync:
            await _upsert_catalog_entry(
                db,
                ctx,
                entity_type=ENTITY_TYPE_WORKFLOW,
                entity_id=wf.id,
                title=wf.name,
                summary_text=summary,
                metadata_json=_workflow_metadata(wf),
                embedding_client=embedding_client,
                existing=entry,
                lookup_existing=False,
                emb_config=emb_config,
                resolve_emb=False,
            )
            synced += 1

    for node in pool_nodes:
        summary = build_pool_node_summary(node)
        content_hash = _compute_content_hash(summary)
        entry = entry_map.get((ENTITY_TYPE_POOL_NODE, node.id))
        needs_sync = (
            entry is None
            or entry.content_hash != content_hash
            or (
                active_model is not None
                and (entry.embedding is None or entry.embedding_model != active_model)
            )
        )
        if needs_sync:
            await _upsert_catalog_entry(
                db,
                ctx,
                entity_type=ENTITY_TYPE_POOL_NODE,
                entity_id=node.id,
                title=node.name,
                summary_text=summary,
                metadata_json=_pool_node_metadata(node),
                embedding_client=embedding_client,
                existing=entry,
                lookup_existing=False,
                emb_config=emb_config,
                resolve_emb=False,
            )
            synced += 1

    return synced


def _to_match(entry: CatalogEntry, score: float) -> CatalogMatch:
    return CatalogMatch(
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        title=entry.title,
        summary_text=entry.summary_text,
        metadata=dict(entry.metadata_json or {}),
        score=round(float(score), 6),
    )


async def _search_text_candidates(
    db: AsyncSession,
    base_filters: list[Any],
    query: str,
    *,
    limit: int,
) -> list[tuple[CatalogEntry, float]]:
    tokens = _tokenize_query(query)
    if not tokens or limit <= 0:
        return []

    tsquery = func.plainto_tsquery("simple", query)
    fts_match = and_(
        CatalogEntry.search_vector.is_not(None),
        CatalogEntry.search_vector.op("@@")(tsquery),
    )
    ilike_clauses: list[Any] = []
    for tok in tokens:
        pattern = f"%{tok}%"
        ilike_clauses.append(CatalogEntry.title.ilike(pattern))
        ilike_clauses.append(CatalogEntry.summary_text.ilike(pattern))

    rank_expr = func.coalesce(func.ts_rank(CatalogEntry.search_vector, tsquery), 0.0).label("rank")
    stmt = (
        select(CatalogEntry, rank_expr)
        .where(*base_filters, or_(fts_match, *ilike_clauses))
        .order_by(rank_expr.desc(), CatalogEntry.updated_at.desc())
        .limit(max(limit * 2, 20))
    )
    rows = (await db.execute(stmt)).all()

    scored: list[tuple[CatalogEntry, float]] = []
    for row in rows:
        entry = row[0]
        fts_rank = float(row[1] or 0.0)
        haystack = f"{entry.title} {entry.summary_text}".lower()
        token_hits = sum(1 for tok in tokens if tok in haystack)
        token_score = token_hits / len(tokens)
        scored.append((entry, fts_rank + token_score))

    scored.sort(
        key=lambda pair: (
            pair[1],
            getattr(pair[0], "updated_at", datetime.min.replace(tzinfo=UTC)),
        ),
        reverse=True,
    )
    return scored[:limit]


async def _search_entity_type(
    db: AsyncSession,
    ctx: TenantContext,
    *,
    entity_type: str,
    query: str,
    top_k: int,
    small_catalog_threshold: int,
    exclude_id: UUID | None = None,
    query_embedding: list[float] | None = None,
    active_model: str | None = None,
) -> list[CatalogMatch]:
    if top_k <= 0:
        return []

    base_filters: list[Any] = [
        CatalogEntry.tenant_id == ctx.tenant_id,
        CatalogEntry.workspace_id == ctx.workspace_id,
        CatalogEntry.entity_type == entity_type,
    ]
    if exclude_id is not None:
        base_filters.append(CatalogEntry.entity_id != exclude_id)

    matches: list[CatalogMatch] = []

    if query_embedding is not None and active_model is not None:
        candidate_limit = max(top_k * 3, 20)
        distance_expr = CatalogEntry.embedding.cosine_distance(query_embedding).label("distance")
        vec_stmt = (
            select(CatalogEntry, distance_expr)
            .where(
                *base_filters,
                CatalogEntry.embedding.is_not(None),
                CatalogEntry.embedding_model == active_model,
            )
            .order_by(distance_expr.asc())
            .limit(candidate_limit)
        )
        vec_rows = (await db.execute(vec_stmt)).all()
        text_rows = await _search_text_candidates(db, base_filters, query, limit=candidate_limit)

        rrf_scores: dict[UUID, float] = {}
        entries_by_id: dict[UUID, CatalogEntry] = {}

        for rank, row in enumerate(vec_rows, start=1):
            entry = row[0]
            entries_by_id[entry.entity_id] = entry
            rrf_scores[entry.entity_id] = rrf_scores.get(entry.entity_id, 0.0) + 1.0 / (RRF_K + rank)

        for rank, (entry, _text_score) in enumerate(text_rows, start=1):
            entries_by_id[entry.entity_id] = entry
            rrf_scores[entry.entity_id] = rrf_scores.get(entry.entity_id, 0.0) + 1.0 / (RRF_K + rank)

        ranked_entries = sorted(
            entries_by_id.values(),
            key=lambda e: (
                rrf_scores[e.entity_id],
                getattr(e, "updated_at", datetime.min.replace(tzinfo=UTC)),
            ),
            reverse=True,
        )[:top_k]
        matches = [_to_match(e, rrf_scores[e.entity_id]) for e in ranked_entries]
    else:
        text_rows = await _search_text_candidates(db, base_filters, query, limit=top_k)
        matches = [_to_match(entry, score) for entry, score in text_rows]

    if len(matches) < top_k:
        count_stmt = (
            select(func.count())
            .select_from(CatalogEntry)
            .where(
                CatalogEntry.tenant_id == ctx.tenant_id,
                CatalogEntry.workspace_id == ctx.workspace_id,
                CatalogEntry.entity_type == entity_type,
            )
        )
        total_count = int((await db.execute(count_stmt)).scalar() or 0)
        if total_count <= small_catalog_threshold:
            matched_ids = {m.entity_id for m in matches}
            fill_filters = [*base_filters]
            if matched_ids:
                fill_filters.append(CatalogEntry.entity_id.not_in(matched_ids))
            fill_stmt = (
                select(CatalogEntry)
                .where(*fill_filters)
                .order_by(CatalogEntry.updated_at.desc())
                .limit(top_k - len(matches))
            )
            fill_rows = (await db.execute(fill_stmt)).scalars().all()
            matches.extend(_to_match(entry, 0.0) for entry in fill_rows)

    return matches


async def search_catalog(
    db: AsyncSession,
    ctx: TenantContext,
    query: str,
    *,
    top_k_workflows: int = 5,
    top_k_nodes: int = 8,
    exclude_workflow_id: UUID | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> CatalogSearchResult:
    """Hybrid pgvector + PostgreSQL FTS/ILIKE catalog search with small-catalog guarantee."""
    emb_config = await resolve_embedding_config(db, ctx)
    query_embedding: list[float] | None = None
    active_model: str | None = None

    if emb_config is not None and query.strip():
        emb_model, api_key, dimensions = emb_config
        client = embedding_client or LiteLLMEmbeddingClient()
        try:
            vectors = await client.aembed(
                [query],
                model=emb_model,
                api_key=api_key,
                dimensions=dimensions,
            )
            if vectors:
                query_embedding = list(vectors[0])
                active_model = emb_model
        except Exception as exc:  # noqa: BLE001 - query embedding failures fall back to FTS/ILIKE
            logger.warning(
                "Catalog query embedding failed with model %s; falling back to FTS/ILIKE: %s",
                emb_model,
                exc,
            )

    workflows = await _search_entity_type(
        db,
        ctx,
        entity_type=ENTITY_TYPE_WORKFLOW,
        query=query,
        top_k=top_k_workflows,
        small_catalog_threshold=SMALL_CATALOG_WORKFLOW_THRESHOLD,
        exclude_id=exclude_workflow_id,
        query_embedding=query_embedding,
        active_model=active_model,
    )
    pool_nodes = await _search_entity_type(
        db,
        ctx,
        entity_type=ENTITY_TYPE_POOL_NODE,
        query=query,
        top_k=top_k_nodes,
        small_catalog_threshold=SMALL_CATALOG_NODE_THRESHOLD,
        exclude_id=None,
        query_embedding=query_embedding,
        active_model=active_model,
    )
    return CatalogSearchResult(workflows=workflows, pool_nodes=pool_nodes)
