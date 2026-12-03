"""phase 5 requirements analyst and run metadata

Revision ID: c4e8f1a2b3d4
Revises: b8f2d1e4a910
Create Date: 2026-12-03 15:25:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8f1a2b3d4"
down_revision: str | None = "b8f2d1e4a910"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Extend runs and requirements tables for Phase 5 Requirements Analyst persistence."""
    # 1. Extend runs
    op.add_column(
        "runs",
        sa.Column("tender_document_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "runs",
        sa.Column("analysis_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "runs",
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_runs_tender_document_id_library_documents"),
        "runs",
        "library_documents",
        ["tender_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_runs_tender_document_id", "runs", ["tender_document_id"], unique=False)

    # 2. Extend requirements
    op.drop_constraint(op.f("ck_requirements_valid_priority"), "requirements", type_="check")
    op.drop_constraint(op.f("ck_requirements_valid_status"), "requirements", type_="check")

    op.create_check_constraint(
        op.f("ck_requirements_valid_priority"),
        "requirements",
        "priority IN ('must', 'should', 'informational', 'Must', 'Should')",
    )
    op.create_check_constraint(
        op.f("ck_requirements_valid_status"),
        "requirements",
        "status IN ('pending', 'met', 'partly_met', 'not_met', 'needs_clarification', "
        "'Met', 'Partly Met', 'Not Met', 'Needs Clarification')",
    )

    op.add_column(
        "requirements",
        sa.Column(
            "source_pages",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "requirements",
        sa.Column("source_section", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "requirements",
        sa.Column("source_excerpt", sa.Text(), nullable=True),
    )
    op.add_column(
        "requirements",
        sa.Column("language", sa.String(length=8), nullable=True),
    )
    op.add_column(
        "requirements",
        sa.Column("requirement_type", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "requirements",
        sa.Column("confidence", sa.Float(), nullable=True),
    )
    op.add_column(
        "requirements",
        sa.Column("is_explicit", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "requirements",
        sa.Column(
            "clarification_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "requirements",
        sa.Column(
            "related_requirement_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    """Revert Phase 5 schema extensions."""
    op.drop_column("requirements", "related_requirement_ids")
    op.drop_column("requirements", "clarification_required")
    op.drop_column("requirements", "is_explicit")
    op.drop_column("requirements", "confidence")
    op.drop_column("requirements", "requirement_type")
    op.drop_column("requirements", "language")
    op.drop_column("requirements", "source_excerpt")
    op.drop_column("requirements", "source_section")
    op.drop_column("requirements", "source_pages")

    op.drop_constraint(op.f("ck_requirements_valid_status"), "requirements", type_="check")
    op.drop_constraint(op.f("ck_requirements_valid_priority"), "requirements", type_="check")
    op.create_check_constraint(
        op.f("ck_requirements_valid_priority"),
        "requirements",
        "priority IN ('Must', 'Should')",
    )
    op.create_check_constraint(
        op.f("ck_requirements_valid_status"),
        "requirements",
        "status IN ('Met', 'Partly Met', 'Not Met', 'Needs Clarification')",
    )

    op.drop_index("ix_runs_tender_document_id", table_name="runs")
    op.drop_constraint(
        op.f("fk_runs_tender_document_id_library_documents"), "runs", type_="foreignkey"
    )
    op.drop_column("runs", "error_message")
    op.drop_column("runs", "analysis_result")
    op.drop_column("runs", "tender_document_id")
