"""phase 7 and 8 researcher evidence, estimator pricing, and parallel run state

Revision ID: e8b4c2d1a7f3
Revises: d7a9c3e5f1b2
Create Date: 2026-12-03 18:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8b4c2d1a7f3"
down_revision: str | None = "d7a9c3e5f1b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Phase 7-8 Run branch state columns, evidence_items table, and estimates table."""
    # 1. Extend runs with independent parallel branch status & persisted outputs
    op.add_column(
        "runs",
        sa.Column(
            "research_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "estimation_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "parallel_execution_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
    )
    op.add_column(
        "runs",
        sa.Column("research_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "runs",
        sa.Column("estimation_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("runs", sa.Column("research_error", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("estimation_error", sa.Text(), nullable=True))

    op.create_check_constraint(
        op.f("ck_runs_valid_research_status"),
        "runs",
        "research_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
    )
    op.create_check_constraint(
        op.f("ck_runs_valid_estimation_status"),
        "runs",
        "estimation_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
    )
    op.create_check_constraint(
        op.f("ck_runs_valid_parallel_execution_status"),
        "runs",
        "parallel_execution_status IN ('pending', 'waiting_approval', 'running', "
        "'partial_completed', 'completed', 'failed', 'retry_required')",
    )

    # 2. Create evidence_items table
    op.create_table(
        "evidence_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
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
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_id", sa.String(length=64), nullable=False),
        sa.Column(
            "requirements_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "related_requirement_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("source_document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_chunk_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_document_title", sa.String(length=512), nullable=False),
        sa.Column("source_document_type", sa.String(length=32), nullable=False),
        sa.Column(
            "data_classification",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'production'"),
        ),
        sa.Column(
            "original_language",
            sa.String(length=8),
            nullable=False,
            server_default=sa.text("'en'"),
        ),
        sa.Column("exact_excerpt", sa.Text(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("section_heading", sa.String(length=512), nullable=True),
        sa.Column("source_location", sa.String(length=255), nullable=False),
        sa.Column("proposal_section", sa.String(length=128), nullable=True),
        sa.Column("relevance_score", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "retrieval_method",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'pgvector_cosine'"),
        ),
        sa.Column(
            "supporting_explanation",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "verification_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'contextual'"),
        ),
        sa.CheckConstraint(
            "original_language IN ('en', 'fr')",
            name=op.f("ck_evidence_items_valid_original_language"),
        ),
        sa.CheckConstraint(
            "verification_status IN ('directly_supported', 'partially_relevant', "
            "'contextual', 'no_matching_evidence')",
            name=op.f("ck_evidence_items_valid_verification_status"),
        ),
        sa.CheckConstraint(
            "relevance_score >= 0 AND relevance_score <= 1",
            name=op.f("ck_evidence_items_valid_relevance"),
        ),
        sa.CheckConstraint(
            "requirements_version >= 1",
            name=op.f("ck_evidence_items_positive_requirements_version"),
        ),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_document_id"], ["library_documents.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["source_chunk_id"], ["library_chunks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_items")),
        sa.UniqueConstraint(
            "run_id", "evidence_id", name=op.f("uq_evidence_items_run_evidence_id")
        ),
    )
    op.create_index("ix_evidence_items_run_id", "evidence_items", ["run_id"], unique=False)
    op.create_index(
        "ix_evidence_items_source_document_id",
        "evidence_items",
        ["source_document_id"],
        unique=False,
    )

    # 3. Create estimates table
    op.create_table(
        "estimates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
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
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "requirements_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("rate_card_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rate_card_version", sa.Integer(), nullable=False),
        sa.Column("estimation_template_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("estimation_template_version", sa.Integer(), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=8),
            nullable=False,
            server_default=sa.text("'USD'"),
        ),
        sa.Column("total_hours", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("base_cost_usd", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("contingency_pct", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("contingency_usd", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("total_cost_usd", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "module_breakdown",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "role_breakdown",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "assumptions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "exclusions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "risks",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("confidence_notes", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "requirements_version >= 1",
            name=op.f("ck_estimates_positive_requirements_version"),
        ),
        sa.CheckConstraint(
            "rate_card_version >= 1",
            name=op.f("ck_estimates_positive_rate_card_version"),
        ),
        sa.CheckConstraint(
            "estimation_template_version >= 1",
            name=op.f("ck_estimates_positive_template_version"),
        ),
        sa.CheckConstraint(
            "total_hours >= 0",
            name=op.f("ck_estimates_non_negative_total_hours"),
        ),
        sa.CheckConstraint(
            "base_cost_usd >= 0",
            name=op.f("ck_estimates_non_negative_base_cost"),
        ),
        sa.CheckConstraint(
            "contingency_pct >= 0 AND contingency_pct <= 100",
            name=op.f("ck_estimates_valid_contingency_pct"),
        ),
        sa.CheckConstraint(
            "contingency_usd >= 0",
            name=op.f("ck_estimates_non_negative_contingency"),
        ),
        sa.CheckConstraint(
            "total_cost_usd >= 0",
            name=op.f("ck_estimates_non_negative_total_cost"),
        ),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rate_card_id"], ["rate_cards.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["estimation_template_id"], ["estimation_templates.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_estimates")),
        sa.UniqueConstraint("run_id", name=op.f("uq_estimates_run_id")),
    )


def downgrade() -> None:
    """Revert Phase 7-8 tables and Run branch columns."""
    op.drop_table("estimates")
    op.drop_index("ix_evidence_items_source_document_id", table_name="evidence_items")
    op.drop_index("ix_evidence_items_run_id", table_name="evidence_items")
    op.drop_table("evidence_items")

    op.drop_constraint(op.f("ck_runs_valid_parallel_execution_status"), "runs", type_="check")
    op.drop_constraint(op.f("ck_runs_valid_estimation_status"), "runs", type_="check")
    op.drop_constraint(op.f("ck_runs_valid_research_status"), "runs", type_="check")
    op.drop_column("runs", "estimation_error")
    op.drop_column("runs", "research_error")
    op.drop_column("runs", "estimation_result")
    op.drop_column("runs", "research_result")
    op.drop_column("runs", "parallel_execution_status")
    op.drop_column("runs", "estimation_status")
    op.drop_column("runs", "research_status")
