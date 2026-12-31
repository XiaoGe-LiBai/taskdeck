"""add endpoint meta fields (default_scan_channel, note, sort_order, is_default)

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-26 22:52:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("service_endpoints") as batch_op:
        batch_op.add_column(
            sa.Column(
                "default_scan_channel",
                sa.String(length=32),
                nullable=False,
                server_default="pcmgr",
            )
        )
        batch_op.add_column(
            sa.Column(
                "note",
                sa.String(length=255),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "sort_order",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch_op.add_column(
            sa.Column(
                "is_default",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("service_endpoints") as batch_op:
        batch_op.drop_column("is_default")
        batch_op.drop_column("sort_order")
        batch_op.drop_column("note")
        batch_op.drop_column("default_scan_channel")
