"""Add archived_at column to cards table for archive/hide support.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-26 22:30:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cards", sa.Column("archived_at", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("cards", "archived_at")
