"""phase 6 checkpoint thread, trace correlation, and approvals

Revision ID: d7a9c3e5f1b2
Revises: c4e8f1a2b3d4
Create Date: 2026-12-03 17:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7a9c3e5f1b2"
down_revision: str | None = "c4e8f1a2b3d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Phase 6 run thread/trace/versioning columns and approval revision fields."""
    # 1. Extend runs
    op.add_column("runs", sa.Column("created_by", sa.String(length=255), nullable=True))
    op.add_column("runs", sa.Column("langgraph_thread_id", sa.String(length=128), nullable=True))
    op.add_column("runs", sa.Column("langfuse_trace_id", sa.String(length=64), nullable=True))
    op.add_column(
        "runs",
        sa.Column(
            "requirements_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )

    op.drop_constraint(op.f("ck_runs_valid_status"), "runs", type_="check")
    op.create_check_constraint(
        op.f("ck_runs_valid_status"),
        "runs",
        "status IN ('pending', 'running', 'awaiting_approval', "
        "'rejected', 'completed', 'failed', 'cancelled')",
    )
    op.create_check_constraint(
        op.f("ck_runs_positive_requirements_version"),
        "runs",
        "requirements_version >= 1",
    )
    op.create_index("ix_runs_langgraph_thread_id", "runs", ["langgraph_thread_id"], unique=True)

    # 2. Extend approvals
    op.add_column("approvals", sa.Column("rejection_reason", sa.Text(), nullable=True))
    op.add_column("approvals", sa.Column("requirements_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Revert Phase 6 run and approval extensions."""
    op.drop_column("approvals", "requirements_version")
    op.drop_column("approvals", "rejection_reason")

    op.drop_index("ix_runs_langgraph_thread_id", table_name="runs")
    op.drop_constraint(op.f("ck_runs_positive_requirements_version"), "runs", type_="check")
    op.drop_constraint(op.f("ck_runs_valid_status"), "runs", type_="check")
    op.create_check_constraint(
        op.f("ck_runs_valid_status"),
        "runs",
        "status IN ('pending', 'running', 'awaiting_approval', 'completed', 'failed', 'cancelled')",
    )

    op.drop_column("runs", "requirements_version")
    op.drop_column("runs", "langfuse_trace_id")
    op.drop_column("runs", "langgraph_thread_id")
    op.drop_column("runs", "created_by")
