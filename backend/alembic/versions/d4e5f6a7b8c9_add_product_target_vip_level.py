"""Add target_vip_level column to products table for single-source-of-truth VIP product config.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-26 22:25:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("target_vip_level", sa.Integer(), nullable=False, server_default="0"),
    )
    op.execute(
        "UPDATE products SET target_vip_level = 1 WHERE code = 'vip-month' OR (product_type = 'vip' AND grant_value < 180)"
    )
    op.execute(
        "UPDATE products SET target_vip_level = 2 WHERE code = 'vip-year' OR (product_type = 'vip' AND grant_value >= 180)"
    )


def downgrade() -> None:
    op.drop_column("products", "target_vip_level")
