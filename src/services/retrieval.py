"""Semantic retrieval service over pgvector with strict benchmark/tender isolation."""

from __future__ import annotations

import time
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings, get_settings
from src.database.models.evidence_item import EvidenceItem as EvidenceItemORM
from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.database.models.run import Run
from src.providers.cost_tracker import (
    DEFAULT_RUN_BUDGET_USD,
    calculate_embedding_cost_usd,
    record_step_cost,
    reserve_budget_step,
)
from src.providers.embeddings import EmbeddingProvider, GeminiEmbeddingProvider
from src.schemas.evidence import ResearchResult
from src.schemas.knowledge import (
    RETRIEVAL_ELIGIBLE_CATEGORIES,
    RETRIEVAL_ELIGIBLE_CLASSIFICATIONS,
    LanguageCode,
    RetrievedPassage,
)
from src.services.library_queries import _apply_document_access_filter


class RetrievalService:
    """Executes semantic similarity search with mandatory source attribution and isolation."""

    def __init__(
        self,
        *,
        embedder: EmbeddingProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._embedder = embedder or GeminiEmbeddingProvider.from_settings(self._settings)

    def _search_with_vector(
        self,
        session: Session,
        query_vector: list[float],
        *,
        language: LanguageCode | None = None,
        categories: list[str] | None = None,
        include_production: bool = True,
        include_synthetic: bool = False,
        approved_only: bool = True,
        top_k: int = 5,
        actor: str | None = None,
        tenant_id: str | None = None,
        settings: Settings | None = None,
        oidc_claims: Mapping[str, Any] | None = None,
    ) -> list[RetrievedPassage]:
        distance_expr = LibraryChunk.embedding.cosine_distance(query_vector)

        allowed_classifications: list[str] = []
        if include_production:
            allowed_classifications.append("production")
        if include_synthetic:
            allowed_classifications.append("synthetic_test_data")

        stmt = (
            select(LibraryChunk, LibraryDocument, distance_expr.label("distance"))
            .join(LibraryDocument, LibraryChunk.document_id == LibraryDocument.id)
            .where(
                LibraryDocument.document_type.in_(RETRIEVAL_ELIGIBLE_CATEGORIES),
                LibraryDocument.data_classification.in_(RETRIEVAL_ELIGIBLE_CLASSIFICATIONS),
                LibraryDocument.data_classification.in_(allowed_classifications),
                LibraryDocument.visibility.notin_(("quarantined", "benchmark_restricted")),
                LibraryDocument.approval_status != "archived",
                LibraryDocument.ingestion_status != "archived",
                LibraryDocument.is_latest.is_(True),
                LibraryChunk.embedding.is_not(None),
                LibraryChunk.embedding_dimensions == self._embedder.dimensions,
            )
        )
        stmt = _apply_document_access_filter(
            stmt,
            actor=actor,
            tenant_id=tenant_id,
            settings=settings or self._settings,
            oidc_claims=oidc_claims,
        )

        if approved_only:
            stmt = stmt.where(LibraryDocument.approval_status == "approved")

        if language is not None:
            stmt = stmt.where(LibraryDocument.language == language)

        if categories:
            safe_categories = [c for c in categories if c in RETRIEVAL_ELIGIBLE_CATEGORIES]
            if not safe_categories:
                return []
            stmt = stmt.where(LibraryDocument.document_type.in_(safe_categories))

        stmt = stmt.order_by(distance_expr.asc()).limit(max(1, min(top_k, 50)))
        rows = session.execute(stmt).all()

        results: list[RetrievedPassage] = []
        for chunk, doc, distance in rows:
            dist_val = float(distance) if distance is not None else 1.0
            results.append(
                RetrievedPassage(
                    chunk_id=chunk.id,
                    document_id=doc.id,
                    document_title=doc.title,
                    document_type=doc.document_type,
                    data_classification=doc.data_classification,
                    language=doc.language,
                    document_version=doc.version,
                    source_url=doc.source_url,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    section_heading=chunk.section_heading,
                    similarity_score=max(0.0, round(1.0 - dist_val, 4)),
                    content=chunk.content,
                )
            )
        return results

    def search(
        self,
        session: Session,
        query: str,
        *,
        language: LanguageCode | None = None,
        categories: list[str] | None = None,
        include_production: bool = True,
        include_synthetic: bool = False,
        approved_only: bool = True,
        top_k: int = 5,
        actor: str | None = None,
        tenant_id: str | None = None,
        settings: Settings | None = None,
        oidc_claims: Mapping[str, Any] | None = None,
    ) -> list[RetrievedPassage]:
        """Search indexed chunks while excluding benchmarks, tenders, and archived documents."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return []
        if not include_production and not include_synthetic:
            return []

        query_vector = self._embedder.embed_query(cleaned_query)
        return self._search_with_vector(
            session,
            query_vector,
            language=language,
            categories=categories,
            include_production=include_production,
            include_synthetic=include_synthetic,
            approved_only=approved_only,
            top_k=top_k,
            actor=actor,
            tenant_id=tenant_id,
            settings=settings,
            oidc_claims=oidc_claims,
        )

    def search_many(
        self,
        session: Session,
        queries: list[str],
        *,
        language: LanguageCode | None = None,
        categories: list[str] | None = None,
        include_production: bool = True,
        include_synthetic: bool = True,
        approved_only: bool = True,
        top_k_per_query: int = 4,
        min_similarity: float = 0.35,
        run_id: UUID | None = None,
        idempotency_prefix: str | None = None,
        budget_usd: Decimal = DEFAULT_RUN_BUDGET_USD,
    ) -> tuple[list[RetrievedPassage], int]:
        """Batch-embed multiple targeted queries and return deduplicated passages + duration_ms."""
        cleaned = [q.strip() for q in queries if q and q.strip()]
        if not cleaned or (not include_production and not include_synthetic):
            return [], 0

        embed_cost = calculate_embedding_cost_usd(cleaned)
        embed_key = (
            f"{idempotency_prefix}:embeddings"
            if idempotency_prefix
            else (f"researcher:{run_id}:embeddings" if run_id else None)
        )
        if run_id is not None and embed_key is not None:
            reserve_budget_step(
                session,
                run_id=run_id,
                agent_name="researcher",
                step_name="embed_queries",
                idempotency_key=embed_key,
                estimated_cost_usd=embed_cost,
                budget_usd=budget_usd,
                lock_row=True,
            )

        t0 = time.perf_counter()
        vectors = [self._embedder.embed_query(q) for q in cleaned]

        if run_id is not None and embed_key is not None:
            record_step_cost(
                session,
                run_id=run_id,
                agent_name="researcher",
                step_name="embed_queries",
                idempotency_key=embed_key,
                status="completed",
                provider="gemini",
                model=getattr(self._embedder, "model_name", "gemini-embedding-001"),
                cost_usd=embed_cost,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )

        best_by_chunk: dict[UUID, RetrievedPassage] = {}
        for vec in vectors:
            passages = self._search_with_vector(
                session,
                vec,
                language=language,
                categories=categories,
                include_production=include_production,
                include_synthetic=include_synthetic,
                approved_only=approved_only,
                top_k=top_k_per_query,
            )
            for p in passages:
                if p.similarity_score < min_similarity:
                    continue
                existing = best_by_chunk.get(p.chunk_id)
                if existing is None or p.similarity_score > existing.similarity_score:
                    best_by_chunk[p.chunk_id] = p

        deduped = sorted(
            best_by_chunk.values(),
            key=lambda item: item.similarity_score,
            reverse=True,
        )
        duration_ms = int((time.perf_counter() - t0) * 1000)
        return deduped, duration_ms


def format_source_location(passage: RetrievedPassage) -> str:
    """Build an honest source location string without fabricating page numbers."""
    if passage.page_start is not None:
        if passage.page_end is not None and passage.page_end != passage.page_start:
            base = f"Pages {passage.page_start}-{passage.page_end}"
        else:
            base = f"Page {passage.page_start}"
        if passage.section_heading:
            return f"{base} · {passage.section_heading}"
        return base
    if passage.section_heading:
        return f"Section: {passage.section_heading}"
    return "Document chunk"


def save_research_result(
    session: Session,
    *,
    run_id: UUID,
    result: ResearchResult,
) -> list[EvidenceItemORM]:
    """Persist validated Researcher output and normalized EvidenceItem rows idempotently."""
    run = session.get(Run, run_id)
    if run is None:
        raise ValueError(f"Run {run_id} does not exist.")

    bound = result.model_copy(update={"run_id": run_id})
    run.research_result = bound.model_dump(mode="json")

    existing_rows = list(
        session.scalars(select(EvidenceItemORM).where(EvidenceItemORM.run_id == run_id)).all()
    )
    by_eid = {row.evidence_id: row for row in existing_rows}
    incoming_ids = {item.evidence_id for item in bound.evidence_items}

    for eid, row in by_eid.items():
        if eid not in incoming_ids:
            session.delete(row)

    persisted: list[EvidenceItemORM] = []
    for item in bound.evidence_items:
        target_row = by_eid.get(item.evidence_id)
        if target_row is None:
            target_row = EvidenceItemORM(run_id=run_id, evidence_id=item.evidence_id)
            session.add(target_row)
        target_row.requirements_version = item.requirements_version
        target_row.related_requirement_ids = list(item.related_requirement_ids)
        target_row.source_document_id = item.source_document_id
        target_row.source_chunk_id = item.source_chunk_id
        target_row.source_document_title = item.source_document_title
        target_row.source_document_type = item.source_document_type
        target_row.data_classification = item.data_classification
        target_row.original_language = item.original_language
        target_row.exact_excerpt = item.exact_excerpt
        target_row.page_start = item.page_start
        target_row.page_end = item.page_end
        target_row.section_heading = item.section_heading
        target_row.source_location = item.source_location
        target_row.proposal_section = item.proposal_section
        target_row.relevance_score = item.relevance_score
        target_row.retrieval_method = item.retrieval_method
        target_row.supporting_explanation = item.supporting_explanation
        target_row.verification_status = item.verification_status
        persisted.append(target_row)

    session.flush()
    return persisted


def load_research_result(session: Session, run_id: UUID) -> ResearchResult | None:
    """Load and validate the persisted ResearchResult JSONB for a run, if present."""
    run = session.get(Run, run_id)
    if run is None or not run.research_result:
        return None
    return ResearchResult.model_validate(run.research_result)
