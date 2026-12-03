"""Let a manager leave a session out of billing, with a reason.

Revision ID: 20261202_0006
Revises: 20260831_0005
Create Date: 2026-12-02

A duplicate row could only be "decided" and then billed as measured. The
`discarded` status already existed and every reader already skipped it; nothing
set it. These columns say who left the session out, when and why, while it is
out. Each exclusion and restore is also an audit event.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261202_0006"
down_revision: str | None = "20260831_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Batch mode: SQLite cannot add a foreign key to an existing table, so it
    # rebuilds the table there; PostgreSQL gets plain ALTER TABLE statements.
    with op.batch_alter_table("charging_sessions") as batch:
        batch.add_column(
            sa.Column("excluded_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(sa.Column("excluded_by", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("exclusion_reason", sa.Text(), nullable=True))
        batch.create_foreign_key(
            "charging_sessions_excluded_by_fkey",
            "profiles",
            ["excluded_by"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("charging_sessions") as batch:
        batch.drop_constraint(
            "charging_sessions_excluded_by_fkey", type_="foreignkey"
        )
        batch.drop_column("exclusion_reason")
        batch.drop_column("excluded_by")
        batch.drop_column("excluded_at")
