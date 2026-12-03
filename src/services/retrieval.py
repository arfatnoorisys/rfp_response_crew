"""Semantic retrieval service over pgvector with strict benchmark/tender isolation."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings, get_settings
from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.providers.embeddings import EmbeddingProvider, GeminiEmbeddingProvider
from src.schemas.knowledge import (
    RETRIEVAL_ELIGIBLE_CATEGORIES,
    RETRIEVAL_ELIGIBLE_CLASSIFICATIONS,
    LanguageCode,
    RetrievedPassage,
)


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
    ) -> list[RetrievedPassage]:
        """Search indexed chunks while excluding benchmarks, tenders, and archived documents."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return []
        if not include_production and not include_synthetic:
            return []

        query_vector = self._embedder.embed_query(cleaned_query)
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
                LibraryDocument.approval_status != "archived",
                LibraryDocument.ingestion_status != "archived",
                LibraryDocument.is_latest.is_(True),
                LibraryChunk.embedding.is_not(None),
                LibraryChunk.embedding_dimensions == self._embedder.dimensions,
            )
        )

        if approved_only:
            stmt = stmt.where(
                (LibraryDocument.approval_status == "approved")
                | (LibraryDocument.data_classification == "synthetic_test_data")
            )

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
