"""Split checkin_records unique constraint to (user_id, date, kind) for independent daily + surprise check-in.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-26 21:45:00
"""
from __future__ import annotations

from alembic import op

revision = "c3d4e5f6a7b8"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("checkin_records", schema=None) as batch_op:
        batch_op.drop_constraint("uq_checkin_user_date", type_="unique")
        batch_op.create_unique_constraint(
            "uq_checkin_user_date_kind",
            ["user_id", "date", "kind"],
        )


def downgrade() -> None:
    with op.batch_alter_table("checkin_records", schema=None) as batch_op:
        batch_op.drop_constraint("uq_checkin_user_date_kind", type_="unique")
        batch_op.create_unique_constraint(
            "uq_checkin_user_date",
            ["user_id", "date"],
        )
