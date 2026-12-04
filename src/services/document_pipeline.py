"""End-to-end document upload, extraction, chunking, embedding, and lifecycle service."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.config import Settings, get_settings
from src.database.models.library_chunk import LibraryChunk
from src.database.models.library_document import LibraryDocument
from src.providers.embeddings import EmbeddingProvider, GeminiEmbeddingProvider
from src.schemas.knowledge import (
    ALLOWED_FORMATS_BY_CATEGORY,
    BENCHMARK_CATEGORIES,
    RETRIEVAL_ELIGIBLE_CATEGORIES,
    RETRIEVAL_ELIGIBLE_CLASSIFICATIONS,
    DocumentUploadInput,
    ExtractionResult,
    SupportedFormat,
)
from src.services.auth_service import BENCHMARK_ROLES, require_role
from src.services.chunking import chunk_extracted_document
from src.services.extraction import ExtractionError, extract_document
from src.services.file_validation import validate_uploaded_file
from src.storage.s3 import (
    S3Storage,
    benchmark_key,
    library_proposal_key,
    noorisys_case_study_key,
    supporting_document_key,
    tender_document_key,
)


class DuplicateDocumentError(ValueError):
    """Raised when an uploaded file matches an existing document's SHA-256 hash."""

    def __init__(self, message: str, *, existing_document_id: UUID) -> None:
        super().__init__(message)
        self.existing_document_id = existing_document_id


class DocumentNotFoundError(LookupError):
    """Raised when a requested document does not exist."""


class DocumentPipelineError(RuntimeError):
    """Raised when persistence fails after S3 upload, carrying recovery context."""


def build_object_key(
    document_id: UUID,
    filename: str,
    *,
    document_type: str,
    data_classification: str,
    version: int = 1,
) -> str:
    """Resolve the canonical S3 object key for a Phase 4 document category."""
    if document_type == "tender":
        return tender_document_key(document_id, filename, version=version)
    if document_type == "proposal":
        return library_proposal_key(
            document_id,
            filename,
            is_synthetic=(data_classification == "synthetic_test_data"),
            version=version,
        )
    if document_type == "case_study":
        return noorisys_case_study_key(document_id, filename, version=version)
    if document_type == "answer_key":
        return benchmark_key("answer-keys", document_id, filename, version=version)
    if document_type == "tech_lead_estimate":
        return benchmark_key("tech-lead-estimates", document_id, filename, version=version)
    return supporting_document_key(
        document_id, filename, classification=data_classification, version=version
    )


def _is_retrieval_eligible(doc: LibraryDocument) -> bool:
    return (
        doc.document_type in RETRIEVAL_ELIGIBLE_CATEGORIES
        and doc.data_classification in RETRIEVAL_ELIGIBLE_CLASSIFICATIONS
        and doc.approval_status != "archived"
        and doc.ingestion_status != "archived"
    )


class DocumentPipelineService:
    """Coordinates file validation, S3 storage, extraction, chunking, and pgvector indexing."""

    def __init__(
        self,
        *,
        storage: S3Storage,
        embedder: EmbeddingProvider | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._storage = storage
        self._settings = settings or get_settings()
        self._embedder = embedder or GeminiEmbeddingProvider.from_settings(self._settings)

    def upload_and_process(
        self,
        session: Session,
        *,
        filename: str,
        data: bytes,
        metadata: DocumentUploadInput,
        mime_type: str | None = None,
        version: int = 1,
        parent_document_id: UUID | None = None,
        actor: str | None = None,
        tenant_id: str | None = None,
        oidc_claims: Mapping[str, Any] | None = None,
    ) -> LibraryDocument:
        """Validate, deduplicate, store in S3, persist metadata, extract, chunk, and embed."""
        if (
            metadata.document_type in BENCHMARK_CATEGORIES
            or metadata.data_classification == "benchmark_confidential"
        ):
            require_role(
                actor,
                allowed_roles=BENCHMARK_ROLES,
                settings=self._settings,
                oidc_claims=oidc_claims,
                resource_name="benchmark upload",
            )
        safe_name, fmt, content_hash = validate_uploaded_file(
            filename,
            data,
            max_size_mb=self._settings.max_upload_size_mb,
            mime_type=mime_type,
            allowed_formats=ALLOWED_FORMATS_BY_CATEGORY.get(metadata.document_type),
        )

        existing = session.scalar(
            select(LibraryDocument).where(LibraryDocument.content_hash == content_hash)
        )
        if existing is not None:
            raise DuplicateDocumentError(
                f"Duplicate file detected (matches '{existing.title}', id={existing.id}).",
                existing_document_id=existing.id,
            )

        if metadata.associated_tender_id is not None:
            tender = session.get(LibraryDocument, metadata.associated_tender_id)
            if tender is None or tender.document_type != "tender":
                raise ValueError("associated_tender_id must reference an existing tender document.")

        doc_id = uuid4()
        storage_key = build_object_key(
            doc_id,
            safe_name,
            document_type=metadata.document_type,
            data_classification=metadata.data_classification,
            version=version,
        )

        self._storage.upload_bytes(
            storage_key,
            data,
            content_type=mime_type,
            metadata={
                "original_filename": safe_name,
                "document_id": str(doc_id),
                "document_type": metadata.document_type,
                "data_classification": metadata.data_classification,
            },
        )

        if (
            metadata.document_type in BENCHMARK_CATEGORIES
            or metadata.data_classification == "benchmark_confidential"
        ):
            visibility = "benchmark_restricted"
        elif (
            metadata.document_type in RETRIEVAL_ELIGIBLE_CATEGORIES
            and metadata.data_classification in RETRIEVAL_ELIGIBLE_CLASSIFICATIONS
            and metadata.approval_status == "approved"
        ):
            visibility = "tenant_shared"
        else:
            visibility = "private"

        doc = LibraryDocument(
            id=doc_id,
            title=metadata.title.strip(),
            created_by=actor.strip() if isinstance(actor, str) and actor.strip() else None,
            tenant_id=tenant_id.strip()
            if isinstance(tenant_id, str) and tenant_id.strip()
            else None,
            visibility=visibility,
            document_type=metadata.document_type,
            data_classification=metadata.data_classification,
            approval_status=metadata.approval_status,
            language=metadata.language,
            original_filename=safe_name,
            storage_key=storage_key,
            content_hash=content_hash,
            file_format=fmt,
            version=version,
            is_latest=True,
            parent_document_id=parent_document_id,
            associated_tender_id=metadata.associated_tender_id,
            source_type=metadata.source_type,
            source_url=metadata.source_url,
            client_or_project_name=metadata.client_or_project_name,
            industry=metadata.industry,
            description=metadata.description,
            effective_date=metadata.effective_date,
            doc_metadata={},
            extraction_metadata={},
            ingestion_status="uploaded",
        )
        try:
            session.add(doc)
            session.flush()
        except Exception as exc:
            raise DocumentPipelineError(
                f"Database persistence failed after S3 upload (key='{storage_key}'): {exc}"
            ) from exc

        self._process_document(session, doc, raw_bytes=data)
        return doc

    def upload_new_version(
        self,
        session: Session,
        previous_document_id: UUID,
        *,
        filename: str,
        data: bytes,
        mime_type: str | None = None,
    ) -> LibraryDocument:
        """Upload a new version, preserving history and retiring old chunks."""
        prev = session.get(LibraryDocument, previous_document_id)
        if prev is None:
            raise DocumentNotFoundError(f"Document '{previous_document_id}' not found.")

        metadata = DocumentUploadInput(
            title=prev.title,
            document_type=prev.document_type,  # type: ignore[arg-type]
            data_classification=prev.data_classification,  # type: ignore[arg-type]
            language=prev.language,  # type: ignore[arg-type]
            source_type=prev.source_type,
            source_url=prev.source_url,
            client_or_project_name=prev.client_or_project_name,
            industry=prev.industry,
            description=prev.description,
            effective_date=prev.effective_date,
            approval_status=prev.approval_status,  # type: ignore[arg-type]
            associated_tender_id=prev.associated_tender_id,
        )
        prev.is_latest = False
        session.flush()
        return self.upload_and_process(
            session,
            filename=filename,
            data=data,
            metadata=metadata,
            mime_type=mime_type,
            version=prev.version + 1,
            parent_document_id=prev.id,
        )

    def reprocess_document(self, session: Session, document_id: UUID) -> LibraryDocument:
        """Retry or re-run extraction, chunking, and embedding for an existing document."""
        doc = session.get(LibraryDocument, document_id)
        if doc is None:
            raise DocumentNotFoundError(f"Document '{document_id}' not found.")
        if doc.approval_status == "archived":
            raise ValueError("Archived documents cannot be reprocessed.")

        cached_extraction = self._load_cached_extraction(doc)
        if cached_extraction is not None:
            self._process_document(session, doc, cached_extraction=cached_extraction)
        else:
            max_bytes = self._settings.max_upload_size_mb * 1024 * 1024
            raw_bytes = self._storage.download_bytes(doc.storage_key, max_bytes=max_bytes)
            self._process_document(session, doc, raw_bytes=raw_bytes)
        return doc

    def download_original(self, session: Session, document_id: UUID) -> tuple[str, bytes]:
        """Download the original binary file for a document from S3."""
        doc = session.get(LibraryDocument, document_id)
        if doc is None:
            raise DocumentNotFoundError(f"Document '{document_id}' not found.")
        max_bytes = self._settings.max_upload_size_mb * 1024 * 1024
        return doc.original_filename, self._storage.download_bytes(
            doc.storage_key, max_bytes=max_bytes
        )

    def set_approval_status(
        self,
        session: Session,
        document_id: UUID,
        status: str,
    ) -> LibraryDocument:
        """Approve, reject, or archive a document; archiving excludes chunks from retrieval."""
        doc = session.get(LibraryDocument, document_id)
        if doc is None:
            raise DocumentNotFoundError(f"Document '{document_id}' not found.")
        doc.approval_status = status
        if status == "archived":
            doc.ingestion_status = "archived"
            doc.is_latest = False
        session.flush()
        return doc

    def _load_cached_extraction(self, doc: LibraryDocument) -> ExtractionResult | None:
        raw_meta = doc.extraction_metadata or {}
        if "pages" not in raw_meta:
            return None
        try:
            return ExtractionResult.model_validate(raw_meta)
        except Exception:
            return None

    def _process_document(
        self,
        session: Session,
        doc: LibraryDocument,
        *,
        raw_bytes: bytes | None = None,
        cached_extraction: ExtractionResult | None = None,
    ) -> None:
        doc.processing_error = None
        try:
            if cached_extraction is None:
                if raw_bytes is None:
                    raw_bytes = self._storage.download_bytes(doc.storage_key)
                doc.ingestion_status = "extracting"
                session.flush()
                fmt: SupportedFormat = doc.file_format  # type: ignore[assignment]
                extraction = extract_document(str(doc.id), raw_bytes, fmt)
                doc.extraction_metadata = extraction.model_dump(mode="json")
            else:
                extraction = cached_extraction

            if extraction.needs_manual_review and not extraction.full_text.strip():
                doc.ingestion_status = "needs_review"
                doc.processing_error = "; ".join(extraction.warnings) or "Requires manual review."
                session.flush()
                return

            # Tenders and benchmark files are stored and extracted, never embedded into retrieval.
            if doc.document_type == "tender" or doc.document_type in BENCHMARK_CATEGORIES:
                doc.ingestion_status = (
                    "needs_review" if extraction.needs_manual_review else "indexed"
                )
                session.flush()
                return

            if not _is_retrieval_eligible(doc):
                doc.ingestion_status = "indexed"
                session.flush()
                return

            doc.ingestion_status = "chunking"
            session.flush()
            chunks = chunk_extracted_document(
                extraction,
                document_id=str(doc.id),
                title=doc.title,
                data_classification=doc.data_classification,
                language=doc.language,
                version=doc.version,
                source_url=doc.source_url,
                chunk_size=self._settings.chunk_size_chars,
                chunk_overlap=self._settings.chunk_overlap_chars,
            )

            if not chunks:
                doc.ingestion_status = "needs_review"
                doc.processing_error = "No indexable text chunks could be produced."
                session.flush()
                return

            # Reuse existing embeddings when content hash and model fingerprint match.
            existing_rows = session.scalars(
                select(LibraryChunk).where(LibraryChunk.document_id == doc.id)
            ).all()
            reusable_vectors: dict[str, list[float]] = {
                row.content_hash: list(row.embedding)
                for row in existing_rows
                if row.content_hash
                and row.embedding is not None
                and row.embedding_fingerprint == self._embedder.fingerprint
            }

            to_embed_indices: list[int] = []
            to_embed_texts: list[str] = []
            vectors_by_idx: dict[int, list[float]] = {}

            for idx, ch in enumerate(chunks):
                cached_vec = reusable_vectors.get(ch.content_hash)
                if cached_vec is not None and len(cached_vec) == self._embedder.dimensions:
                    vectors_by_idx[idx] = cached_vec
                else:
                    to_embed_indices.append(idx)
                    to_embed_texts.append(ch.content)

            if to_embed_texts:
                doc.ingestion_status = "embedding"
                session.flush()
                new_vectors = self._embedder.embed_documents(to_embed_texts)
                for idx, vec in zip(to_embed_indices, new_vectors, strict=True):
                    if len(vec) != self._embedder.dimensions:
                        raise ValueError(
                            f"Vector dimension mismatch: expected {self._embedder.dimensions}, "
                            f"got {len(vec)}."
                        )
                    vectors_by_idx[idx] = vec

            # Replace chunks cleanly so reprocessing never creates duplicate chunks.
            session.execute(delete(LibraryChunk).where(LibraryChunk.document_id == doc.id))
            session.flush()

            for idx, ch in enumerate(chunks):
                session.add(
                    LibraryChunk(
                        document_id=doc.id,
                        chunk_index=ch.chunk_index,
                        content=ch.content,
                        content_hash=ch.content_hash,
                        page_start=ch.page_start,
                        page_end=ch.page_end,
                        section_heading=ch.section_heading,
                        embedding_model=self._embedder.model_name,
                        embedding_dimensions=self._embedder.dimensions,
                        embedding_fingerprint=self._embedder.fingerprint,
                        chunk_metadata=ch.metadata,
                        embedding=vectors_by_idx[idx],
                    )
                )

            doc.ingestion_status = "needs_review" if extraction.needs_manual_review else "indexed"
            session.flush()
        except ExtractionError as exc:
            doc.ingestion_status = "failed"
            doc.processing_error = str(exc)
            session.flush()
        except Exception as exc:
            doc.ingestion_status = "failed"
            doc.processing_error = str(exc)
            session.flush()
