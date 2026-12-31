"""add inject_var_name, inject_format, inject_server_prefix to projects

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-27 22:42:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(
            sa.Column("inject_var_name", sa.String(length=128), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("inject_format", sa.String(length=32), nullable=False, server_default="at")
        )
        batch_op.add_column(
            sa.Column("inject_server_prefix", sa.String(length=128), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("inject_server_prefix")
        batch_op.drop_column("inject_format")
        batch_op.drop_column("inject_var_name")
