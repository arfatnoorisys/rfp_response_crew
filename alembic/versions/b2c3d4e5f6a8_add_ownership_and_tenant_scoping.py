"""Add ownership, tenant scoping, and document visibility controls.

Revision ID: b2c3d4e5f6a8
Revises: a1b2c3d4e5f7
Create Date: 2026-12-04 16:25:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2c3d4e5f6a8"
down_revision: str | None = "a1b2c3d4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add created_by, tenant_id, visibility to library_documents and tenant_id to runs."""
    op.add_column(
        "library_documents",
        sa.Column("created_by", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column("tenant_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "library_documents",
        sa.Column(
            "visibility",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'private'"),
        ),
    )
    op.create_check_constraint(
        "ck_library_documents_valid_visibility",
        "library_documents",
        "visibility IN ('private', 'tenant_shared', 'benchmark_restricted', 'quarantined')",
    )
    op.create_index(
        "ix_library_documents_owner_tenant",
        "library_documents",
        ["created_by", "tenant_id"],
    )
    op.create_index(
        "ix_library_documents_visibility",
        "library_documents",
        ["visibility"],
    )

    # Explicit legacy record classification:
    # 1. Confidential benchmarks -> benchmark_restricted
    op.execute(
        """
        UPDATE library_documents
        SET visibility = 'benchmark_restricted'
        WHERE document_type IN ('answer_key', 'tech_lead_estimate')
           OR data_classification = 'benchmark_confidential'
        """
    )
    # 2. Approved shared company knowledge -> tenant_shared
    op.execute(
        """
        UPDATE library_documents
        SET visibility = 'tenant_shared'
        WHERE document_type IN ('proposal', 'case_study', 'supporting_document')
          AND data_classification IN ('production', 'synthetic_test_data')
          AND approval_status = 'approved'
        """
    )
    # 3. Remaining unowned tenders/private docs -> quarantined until admin assigns owner
    op.execute(
        """
        UPDATE library_documents
        SET visibility = 'quarantined'
        WHERE created_by IS NULL
          AND visibility = 'private'
        """
    )

    op.add_column(
        "runs",
        sa.Column("tenant_id", sa.String(length=128), nullable=True),
    )
    op.create_index("ix_runs_created_by_tenant", "runs", ["created_by", "tenant_id"])


def downgrade() -> None:
    """Remove ownership, tenant scoping, and document visibility columns."""
    op.drop_index("ix_runs_created_by_tenant", table_name="runs")
    op.drop_column("runs", "tenant_id")

    op.drop_index("ix_library_documents_visibility", table_name="library_documents")
    op.drop_index("ix_library_documents_owner_tenant", table_name="library_documents")
    op.drop_constraint("ck_library_documents_valid_visibility", "library_documents", type_="check")
    op.drop_column("library_documents", "visibility")
    op.drop_column("library_documents", "tenant_id")
    op.drop_column("library_documents", "created_by")
