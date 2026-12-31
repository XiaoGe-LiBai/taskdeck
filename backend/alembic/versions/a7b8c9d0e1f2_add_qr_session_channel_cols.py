"""add qr_sessions channel tracking fields

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-26 23:03:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a7b8c9d0e1f2"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("qr_sessions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "scan_channel",
                sa.String(length=32),
                nullable=False,
                server_default="pcmgr",
            )
        )
        batch_op.add_column(
            sa.Column(
                "effective_channel",
                sa.String(length=64),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "channel_mode",
                sa.String(length=32),
                nullable=False,
                server_default="container_default",
            )
        )
        batch_op.add_column(
            sa.Column(
                "channel_forwarded",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("qr_sessions") as batch_op:
        batch_op.drop_column("channel_forwarded")
        batch_op.drop_column("channel_mode")
        batch_op.drop_column("effective_channel")
        batch_op.drop_column("scan_channel")
