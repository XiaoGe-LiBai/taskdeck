"""add composite hot-query indexes and global bound-account uniqueness

Revision ID: i5d6e7f8a9b0
Revises: h4c5d6e7f8a9
Create Date: 2026-12-31 09:05:00.000000
"""
from __future__ import annotations

from alembic import op

revision = "i5d6e7f8a9b0"
down_revision = "h4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_tx_user_created", "points_transactions", ["user_id", "created_at"], unique=False)
    op.create_index("idx_tx_created_at", "points_transactions", ["created_at"], unique=False)
    op.create_index("uq_bound_channel_global_ref", "user_bound_accounts", ["channel", "external_ref"], unique=True)
    op.drop_index("idx_job_logs_id", table_name="job_logs")
    op.create_index("idx_job_logs_key_id", "job_logs", ["job_key", "id"], unique=False)
    op.create_index("idx_job_logs_created_at", "job_logs", ["created_at"], unique=False)
    op.create_index("idx_task_runs_key_started", "task_runs", ["job_key", "started_at"], unique=False)
    op.create_index("idx_task_runs_status", "task_runs", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_task_runs_status", table_name="task_runs")
    op.drop_index("idx_task_runs_key_started", table_name="task_runs")
    op.drop_index("idx_job_logs_created_at", table_name="job_logs")
    op.drop_index("idx_job_logs_key_id", table_name="job_logs")
    op.create_index("idx_job_logs_id", "job_logs", ["id"], unique=False)
    op.drop_index("uq_bound_channel_global_ref", table_name="user_bound_accounts")
    op.drop_index("idx_tx_created_at", table_name="points_transactions")
    op.drop_index("idx_tx_user_created", table_name="points_transactions")
