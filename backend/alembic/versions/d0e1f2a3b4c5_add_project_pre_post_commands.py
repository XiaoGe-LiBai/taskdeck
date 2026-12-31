"""add pre_run_command, post_run_command, pre_run_fail_abort to projects

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-27 21:28:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d0e1f2a3b4c5"
down_revision = "c9d0e1f2a3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("pre_run_command", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("post_run_command", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "pre_run_fail_abort",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("pre_run_fail_abort")
        batch_op.drop_column("post_run_command")
        batch_op.drop_column("pre_run_command")
