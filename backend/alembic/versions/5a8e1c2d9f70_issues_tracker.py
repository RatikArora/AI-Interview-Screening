"""issues tracker

One table for everything that goes wrong, from the backend, the voice agent or
a candidate's browser, shown on the Operations page.

Revision ID: 5a8e1c2d9f70
Revises: b3f21c9a5d4e
Create Date: 2026-12-21 21:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "5a8e1c2d9f70"
down_revision: str | None = "b3f21c9a5d4e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issues",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(length=60), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("interview_id", sa.String(), nullable=True),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("severity IN ('error', 'warning')", name="ck_issues_severity"),
        sa.CheckConstraint("source IN ('backend', 'agent', 'browser')", name="ck_issues_source"),
        sa.ForeignKeyConstraint(["interview_id"], ["interviews.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_issues_created_at", "issues", ["created_at"])
    op.create_index("ix_issues_interview_id", "issues", ["interview_id"])
    op.create_index("ix_issues_kind_created", "issues", ["kind", "created_at"])
    # Same exposure rule as every other table (see b3f21c9a5d4e): the data API
    # roles get nothing, and row-level security is on with no policies.
    op.execute("ALTER TABLE public.issues ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_index("ix_issues_kind_created", table_name="issues")
    op.drop_index("ix_issues_interview_id", table_name="issues")
    op.drop_index("ix_issues_created_at", table_name="issues")
    op.drop_table("issues")
