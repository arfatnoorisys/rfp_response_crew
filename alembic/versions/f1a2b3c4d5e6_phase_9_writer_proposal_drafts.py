"""phase 9 writer proposal drafts and run writer state

Revision ID: f1a2b3c4d5e6
Revises: e8b4c2d1a7f3
Create Date: 2026-12-04 11:45:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: str | None = "e8b4c2d1a7f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Phase 9 Writer status/draft columns on runs and section metadata on drafts."""
    op.add_column(
        "runs",
        sa.Column(
            "writer_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
    )
    op.add_column("runs", sa.Column("writer_error", sa.Text(), nullable=True))
    op.add_column(
        "runs",
        sa.Column("proposal_draft", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_runs_valid_writer_status"),
        "runs",
        "writer_status IN ('pending', 'running', 'completed', 'failed', 'retry_required')",
    )

    op.add_column("drafts", sa.Column("title", sa.String(length=255), nullable=True))
    op.add_column("drafts", sa.Column("section_order", sa.Integer(), nullable=True))
    op.add_column(
        "drafts",
        sa.Column("section_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Remove Phase 9 Writer columns from drafts and runs."""
    op.drop_column("drafts", "section_metadata")
    op.drop_column("drafts", "section_order")
    op.drop_column("drafts", "title")

    op.drop_constraint(op.f("ck_runs_valid_writer_status"), "runs", type_="check")
    op.drop_column("runs", "proposal_draft")
    op.drop_column("runs", "writer_error")
    op.drop_column("runs", "writer_status")
