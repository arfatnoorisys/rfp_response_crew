"""phase 4 knowledge library and business configuration

Revision ID: b8f2d1e4a910
Revises: 3a478531b442
Create Date: 2026-12-02 12:25:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8f2d1e4a910"
down_revision: str | None = "3a478531b442"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply Phase 4 backward-compatible schema extensions."""
    # 1. Extend library_documents
    op.drop_constraint(
        op.f("ck_library_documents_valid_document_type"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("ck_library_documents_valid_ingestion_status"), "library_documents", type_="check"
    )

    op.add_column(
        "library_documents",
        sa.Column(
            "data_classification",
            sa.String(length=32),
            nullable=False,
            server_default="production",
        ),
    )
    op.add_column(
        "library_documents",
        sa.Column(
            "approval_status",
            sa.String(length=32),
            nullable=False,
            server_default="pending_review",
        ),
    )
    op.add_column(
        "library_documents",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "library_documents",
        sa.Column("is_latest", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "library_documents",
        sa.Column("parent_document_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("associated_tender_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("source_type", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("source_url", sa.String(length=1024), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("client_or_project_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("industry", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("description", sa.Text(), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("effective_date", sa.Date(), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column(
            "extraction_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "library_documents",
        sa.Column("processing_error", sa.Text(), nullable=True),
    )

    op.create_foreign_key(
        op.f("fk_library_documents_parent_document_id_library_documents"),
        "library_documents",
        "library_documents",
        ["parent_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_library_documents_associated_tender_id_library_documents"),
        "library_documents",
        "library_documents",
        ["associated_tender_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_check_constraint(
        op.f("ck_library_documents_valid_document_type"),
        "library_documents",
        "document_type IN ('tender', 'proposal', 'case_study', "
        "'answer_key', 'tech_lead_estimate', 'supporting_document')",
    )
    op.create_check_constraint(
        op.f("ck_library_documents_valid_data_classification"),
        "library_documents",
        "data_classification IN ('production', 'synthetic_test_data', "
        "'tender_test_data', 'benchmark_confidential')",
    )
    op.create_check_constraint(
        op.f("ck_library_documents_valid_approval_status"),
        "library_documents",
        "approval_status IN ('pending_review', 'approved', 'rejected', 'archived')",
    )
    op.create_check_constraint(
        op.f("ck_library_documents_valid_ingestion_status"),
        "library_documents",
        "ingestion_status IN ('pending', 'uploaded', 'validating', 'extracting', "
        "'needs_review', 'chunking', 'embedding', 'processing', 'indexed', "
        "'failed', 'archived')",
    )
    op.create_check_constraint(
        op.f("ck_library_documents_positive_version"),
        "library_documents",
        "version >= 1",
    )

    op.create_index(
        "ix_library_documents_classification_status",
        "library_documents",
        ["data_classification", "approval_status", "ingestion_status"],
        unique=False,
    )
    op.create_index(
        "ix_library_documents_associated_tender",
        "library_documents",
        ["associated_tender_id"],
        unique=False,
    )

    # 2. Extend library_chunks
    op.add_column(
        "library_chunks",
        sa.Column("content_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "library_chunks",
        sa.Column("section_heading", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "library_chunks",
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "library_chunks",
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
    )
    op.add_column(
        "library_chunks",
        sa.Column("embedding_fingerprint", sa.String(length=128), nullable=True),
    )
    op.create_index(
        "ix_library_chunks_content_hash",
        "library_chunks",
        ["content_hash"],
        unique=False,
    )

    # 3. Business configuration tables
    op.create_table(
        "rate_cards",
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("entries", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_rate_cards_positive_version")),
        sa.CheckConstraint(
            "status IN ('draft', 'approved', 'archived')",
            name=op.f("ck_rate_cards_valid_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_cards")),
    )

    op.create_table(
        "estimation_templates",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("contingency_pct", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_estimation_templates_positive_version")),
        sa.CheckConstraint(
            "contingency_pct >= 0 AND contingency_pct <= 100",
            name=op.f("ck_estimation_templates_valid_contingency_pct"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_estimation_templates")),
    )

    op.create_table(
        "proposal_templates",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("sections", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("original_filename", sa.String(length=512), nullable=True),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("preview_text", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_proposal_templates_positive_version")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proposal_templates")),
    )


def downgrade() -> None:
    """Revert Phase 4 schema extensions."""
    op.drop_table("proposal_templates")
    op.drop_table("estimation_templates")
    op.drop_table("rate_cards")

    op.drop_index("ix_library_chunks_content_hash", table_name="library_chunks")
    op.drop_column("library_chunks", "embedding_fingerprint")
    op.drop_column("library_chunks", "embedding_dimensions")
    op.drop_column("library_chunks", "embedding_model")
    op.drop_column("library_chunks", "section_heading")
    op.drop_column("library_chunks", "content_hash")

    op.drop_index("ix_library_documents_associated_tender", table_name="library_documents")
    op.drop_index("ix_library_documents_classification_status", table_name="library_documents")
    op.drop_constraint(
        op.f("ck_library_documents_positive_version"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("ck_library_documents_valid_ingestion_status"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("ck_library_documents_valid_approval_status"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("ck_library_documents_valid_data_classification"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("ck_library_documents_valid_document_type"), "library_documents", type_="check"
    )
    op.drop_constraint(
        op.f("fk_library_documents_associated_tender_id_library_documents"),
        "library_documents",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_library_documents_parent_document_id_library_documents"),
        "library_documents",
        type_="foreignkey",
    )
    for col in (
        "processing_error",
        "extraction_metadata",
        "effective_date",
        "description",
        "industry",
        "client_or_project_name",
        "source_url",
        "source_type",
        "associated_tender_id",
        "parent_document_id",
        "is_latest",
        "version",
        "approval_status",
        "data_classification",
    ):
        op.drop_column("library_documents", col)

    op.create_check_constraint(
        op.f("ck_library_documents_valid_document_type"),
        "library_documents",
        "document_type IN ('proposal', 'case_study')",
    )
    op.create_check_constraint(
        op.f("ck_library_documents_valid_ingestion_status"),
        "library_documents",
        "ingestion_status IN ('pending', 'processing', 'indexed', 'failed')",
    )
