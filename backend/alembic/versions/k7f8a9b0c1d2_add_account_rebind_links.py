"""Add account_rebind_links table for TaskDeck-proxied login-free QR rebind links.

Revision ID: k7f8a9b0c1d2
Revises: j6e7f8a9b0c1
Create Date: 2027-01-01 12:40:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "k7f8a9b0c1d2"
down_revision = "j6e7f8a9b0c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "account_rebind_links" not in existing_tables:
        op.create_table(
            "account_rebind_links",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("token_hash", sa.String(length=128), nullable=False),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "bound_account_id",
                sa.Integer(),
                sa.ForeignKey("user_bound_accounts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "endpoint_id",
                sa.Integer(),
                sa.ForeignKey("service_endpoints.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("qr_session_id", sa.String(length=64), nullable=True),
            sa.Column("expires_at", sa.String(length=64), nullable=False),
            sa.Column("used_at", sa.String(length=64), nullable=True),
            sa.Column("revoked_at", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.String(length=64), nullable=False),
        )
        op.create_index(
            "ix_account_rebind_links_token_hash",
            "account_rebind_links",
            ["token_hash"],
            unique=True,
        )
        op.create_index(
            "ix_account_rebind_links_user_id",
            "account_rebind_links",
            ["user_id"],
            unique=False,
        )
        op.create_index(
            "ix_account_rebind_links_bound_account_id",
            "account_rebind_links",
            ["bound_account_id"],
            unique=False,
        )
        op.create_index(
            "ix_account_rebind_links_endpoint_id",
            "account_rebind_links",
            ["endpoint_id"],
            unique=False,
        )
        op.create_index(
            "ix_account_rebind_links_expires_at",
            "account_rebind_links",
            ["expires_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "account_rebind_links" in existing_tables:
        op.drop_index("ix_account_rebind_links_expires_at", table_name="account_rebind_links")
        op.drop_index("ix_account_rebind_links_endpoint_id", table_name="account_rebind_links")
        op.drop_index("ix_account_rebind_links_bound_account_id", table_name="account_rebind_links")
        op.drop_index("ix_account_rebind_links_user_id", table_name="account_rebind_links")
        op.drop_index("ix_account_rebind_links_token_hash", table_name="account_rebind_links")
        op.drop_table("account_rebind_links")
