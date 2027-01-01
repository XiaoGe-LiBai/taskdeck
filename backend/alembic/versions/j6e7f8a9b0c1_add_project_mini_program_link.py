"""Add nullable mini_program_link column to projects table.

Revision ID: j6e7f8a9b0c1
Revises: i5d6e7f8a9b0
Create Date: 2027-01-01 08:40:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "j6e7f8a9b0c1"
down_revision = "i5d6e7f8a9b0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {c["name"] for c in inspector.get_columns("projects")}
    if "mini_program_link" not in existing_cols:
        with op.batch_alter_table("projects") as batch_op:
            batch_op.add_column(sa.Column("mini_program_link", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {c["name"] for c in inspector.get_columns("projects")}
    if "mini_program_link" in existing_cols:
        with op.batch_alter_table("projects") as batch_op:
            batch_op.drop_column("mini_program_link")
