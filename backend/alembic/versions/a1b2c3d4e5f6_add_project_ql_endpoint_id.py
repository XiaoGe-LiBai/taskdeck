"""Add optional ql_endpoint_id to projects for QingLong config.sh sync.

Revision ID: a1b2c3d4e5f6
Revises: 989ff252f4eb
Create Date: 2026-12-26 14:48:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "989ff252f4eb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("ql_endpoint_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_projects_ql_endpoint_id",
            "service_endpoints",
            ["ql_endpoint_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_constraint("fk_projects_ql_endpoint_id", type_="foreignkey")
        batch_op.drop_column("ql_endpoint_id")
