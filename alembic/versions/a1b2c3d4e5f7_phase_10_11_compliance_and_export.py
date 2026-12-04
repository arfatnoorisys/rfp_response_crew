"""phase 10 and 11 compliance reviews, checkpoint 2 approvals, and docx exports

Revision ID: a1b2c3d4e5f7
Revises: f1a2b3c4d5e6
Create Date: 2026-12-04 12:15:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f7"
down_revision: str | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Phase 10/11 review columns on runs and compliance_reviews/proposal_approvals/exports."""
    op.add_column(
        "runs",
        sa.Column(
            "review_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
    )
    op.add_column("runs", sa.Column("review_error", sa.Text(), nullable=True))
    op.add_column(
        "runs",
        sa.Column("review_cycles", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "runs",
        sa.Column("compliance_review", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_runs_valid_review_status"),
        "runs",
        "review_status IN ('pending', 'running', 'passed', 'passed_with_warnings', "
        "'failed', 'needs_human_decision', 'retry_required')",
    )
    op.create_check_constraint(
        op.f("ck_runs_non_negative_review_cycles"),
        "runs",
        "review_cycles >= 0",
    )

    op.create_table(
        "compliance_reviews",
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
        sa.Column("review_version", sa.Integer(), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("requirements_version", sa.Integer(), nullable=False),
        sa.Column("correction_cycle", sa.Integer(), nullable=False),
        sa.Column("overall_status", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("review_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "review_version", name="uq_compliance_reviews_run_version"),
        sa.CheckConstraint("review_version >= 1", name="positive_review_version"),
        sa.CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        sa.CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        sa.CheckConstraint("correction_cycle >= 0 AND correction_cycle <= 2", name="valid_cycle"),
        sa.CheckConstraint(
            "overall_status IN ("
            "'passed', 'passed_with_warnings', 'failed', 'needs_human_decision')",
            name="valid_overall_status",
        ),
    )
    op.create_index("ix_compliance_reviews_run_id", "compliance_reviews", ["run_id"])

    op.create_table(
        "proposal_approvals",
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
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("review_version", sa.Integer(), nullable=False),
        sa.Column("requirements_version", sa.Integer(), nullable=False),
        sa.Column("research_requirements_version", sa.Integer(), nullable=True),
        sa.Column("estimate_requirements_version", sa.Integer(), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=255), nullable=False),
        sa.Column("comments", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        sa.CheckConstraint("review_version >= 1", name="positive_review_version"),
        sa.CheckConstraint("requirements_version >= 1", name="positive_requirements_version"),
        sa.CheckConstraint("decision IN ('approved', 'rejected')", name="valid_decision"),
    )
    op.create_index("ix_proposal_approvals_run_id", "proposal_approvals", ["run_id"])

    op.create_table(
        "proposal_exports",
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
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("review_version", sa.Integer(), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("template_name", sa.String(length=255), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("export_status", sa.String(length=32), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("exported_by", sa.String(length=255), nullable=True),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["approval_id"], ["proposal_approvals.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "idempotency_key", name="uq_proposal_exports_run_idemp"),
        sa.CheckConstraint("proposal_version >= 1", name="positive_proposal_version"),
        sa.CheckConstraint("review_version >= 1", name="positive_review_version"),
        sa.CheckConstraint("template_version >= 1", name="positive_template_version"),
        sa.CheckConstraint("file_size_bytes >= 0", name="non_negative_file_size"),
        sa.CheckConstraint("language IN ('en', 'fr')", name="valid_language"),
        sa.CheckConstraint(
            "export_status IN ('pending', 'completed', 'failed')",
            name="valid_export_status",
        ),
    )
    op.create_index("ix_proposal_exports_run_id", "proposal_exports", ["run_id"])


def downgrade() -> None:
    """Remove Phase 10/11 tables and run columns."""
    op.drop_index("ix_proposal_exports_run_id", table_name="proposal_exports")
    op.drop_table("proposal_exports")
    op.drop_index("ix_proposal_approvals_run_id", table_name="proposal_approvals")
    op.drop_table("proposal_approvals")
    op.drop_index("ix_compliance_reviews_run_id", table_name="compliance_reviews")
    op.drop_table("compliance_reviews")

    op.drop_constraint(op.f("ck_runs_non_negative_review_cycles"), "runs", type_="check")
    op.drop_constraint(op.f("ck_runs_valid_review_status"), "runs", type_="check")
    op.drop_column("runs", "compliance_review")
    op.drop_column("runs", "review_cycles")
    op.drop_column("runs", "review_error")
    op.drop_column("runs", "review_status")
