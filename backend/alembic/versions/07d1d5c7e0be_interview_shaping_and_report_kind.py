"""interview shaping controls and report kind

Two independent additions batched into one revision:

* interviews gain `difficulty` and `focus_areas` — the structured shaping
  controls a recruiter sets when creating an interview.
* reports gain `kind` and swap their one-per-interview uniqueness for one per
  (interview, kind), so a deep re-analysis can be stored alongside the standard
  report instead of overwriting it.

Revision ID: 07d1d5c7e0be
Revises: 23c1f8b1f40a
Create Date: 2026-08-15 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "07d1d5c7e0be"
down_revision: str | None = "23c1f8b1f40a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- interview shaping controls ---
    op.add_column("interviews", sa.Column("difficulty", sa.String(length=20), nullable=True))
    op.add_column(
        "interviews",
        sa.Column("focus_areas", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    # --- report kind ---
    # Existing rows are all the standard report; a server_default backfills them
    # so the column can be NOT NULL, and the ORM sets it explicitly from here on.
    op.add_column(
        "reports",
        sa.Column(
            "kind", sa.String(length=20), nullable=False, server_default="standard"
        ),
    )
    op.drop_constraint("one_report_per_interview", "reports", type_="unique")
    op.create_unique_constraint(
        "one_report_per_interview_kind", "reports", ["interview_id", "kind"]
    )


def downgrade() -> None:
    op.drop_constraint("one_report_per_interview_kind", "reports", type_="unique")
    op.create_unique_constraint("one_report_per_interview", "reports", ["interview_id"])
    op.drop_column("reports", "kind")

    op.drop_column("interviews", "focus_areas")
    op.drop_column("interviews", "difficulty")
