"""SQLAlchemy 2.0 ORM models for TaskDeck v2 — portable across SQLite (WAL) and PostgreSQL."""
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, utc_iso


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    nickname: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    # 'user' | 'admin'
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    # 'normal' | 'banned'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="normal")
    # Stored in cents (分): 100 = 1.00 PTS
    points_balance: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_spent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 0 | 1 | 2
    vip_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vip_expire: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Permanent purchased slots & synced bound-account count (1 row in user_bound_accounts = 1 slot)
    slot_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    slot_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invite_code: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    inviter_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    remark: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_login_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_login_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class InviteCode(Base):
    __tablename__ = "invite_codes"
    __table_args__ = (Index("idx_invite_codes_status_id", "status", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # 'single' | 'limited' | 'permanent'
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="single")
    # 0 = unlimited (for 'permanent')
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 'active' | 'disabled' | 'exhausted'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class EmailWhitelist(Base):
    __tablename__ = "email_whitelist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    used_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class PointsTransaction(Base):
    __tablename__ = "points_transactions"
    __table_args__ = (
        Index("idx_tx_user_id", "user_id", "id"),
        Index("idx_tx_operator_id", "operator_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # daily_check_in | gamble_check_in | lucky_flip | redeem | purchase | enroll | enroll_priority | enroll_refund | admin_adjust | invite_reward
    tx_type: Mapped[str] = mapped_column("type", String(64), nullable=False)
    ref_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operator_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    operator_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class CheckinRecord(Base):
    __tablename__ = "checkin_records"
    __table_args__ = (UniqueConstraint("user_id", "date", name="uq_checkin_user_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Business date in Asia/Shanghai (YYYY-MM-DD)
    date: Mapped[str] = mapped_column(String(16), nullable=False)
    # 'daily' | 'gamble'
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="daily")
    reward: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class MinigameRecord(Base):
    __tablename__ = "minigame_records"
    __table_args__ = (Index("idx_minigame_user_date", "user_id", "date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    game_type: Mapped[str] = mapped_column(String(32), nullable=False, default="lucky_flip")
    # Business date in Asia/Shanghai (YYYY-MM-DD)
    date: Mapped[str] = mapped_column(String(16), nullable=False)
    choice: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    outcome: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reward: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class Card(Base):
    __tablename__ = "cards"
    __table_args__ = (
        Index("idx_cards_status_id", "status", "id"),
        Index("idx_cards_batch_id", "batch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # HKDF-HMAC-SHA256 hex digest (plaintext code is NEVER stored)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    code_mask: Mapped[str] = mapped_column(String(64), nullable=False)
    points_value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    channel_tag: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 'unused' | 'used' | 'void'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unused")
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    used_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 'vip' | 'slot' | 'membership' | 'pack'
    product_type: Mapped[str] = mapped_column(String(32), nullable=False, default="vip")
    grant_value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_price: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    badge: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 'enabled' | 'disabled'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("idx_orders_user_id", "user_id", "id"),
        Index("idx_orders_status", "status"),
        Index("idx_orders_external_trade_no", "external_trade_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    # 'points' | 'epay' | 'alipay' | 'mock'
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="points")
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    points_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 'pending' | 'paid' | 'failed' | 'cancelled' | 'refunded'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    external_trade_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    callback_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    paid_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class ServiceEndpoint(Base):
    __tablename__ = "service_endpoints"
    __table_args__ = (Index("idx_endpoints_kind_status", "kind", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 'qinglong' | 'yyb'
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    lan_warning: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 'active' | 'degraded' | 'standby' | 'disabled'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="standby")
    client_id_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    username_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    integration_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_check: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class UserBoundAccount(Base):
    __tablename__ = "user_bound_accounts"
    __table_args__ = (
        UniqueConstraint("channel", "endpoint_id", "external_ref", name="uq_bound_channel_ep_ref"),
        Index("idx_bound_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    endpoint_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="CASCADE"), nullable=False
    )
    # 'yyb' | 'qinglong'
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    # YYB id / uin / openid (never wxid) or QL env ref
    external_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    nickname: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    # 'active' | 'expired' | 'disabled'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class Project(Base):
    """Activity / automation project catalog."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    # 'yyb' | 'qinglong' | 'custom' | 'xiaocan'
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="qinglong")
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="daily")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 'yyb_qr' | 'env' | 'direct'
    bind_type: Mapped[str] = mapped_column(String(32), nullable=False, default="direct")
    env_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    endpoint_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="SET NULL"), nullable=True
    )
    # Optional target QingLong endpoint for automatic config.sh export syncing
    ql_endpoint_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="SET NULL"), nullable=True
    )
    points_cost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority_cost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reward_hint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    schedule_hint: Mapped[str] = mapped_column(String(64), nullable=False, default="DAILY")
    min_vip_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deadline_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 'enabled' | 'disabled'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")
    featured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    enrolled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class ProjectEnrollment(Base):
    __tablename__ = "project_enrollments"
    __table_args__ = (
        UniqueConstraint("user_id", "project_id", name="uq_enroll_user_project"),
        Index("idx_enroll_project_status", "project_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    bound_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_bound_accounts.id", ondelete="SET NULL"), nullable=True
    )
    # 'enrolled' | 'cancelled' | 'waitlist'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enrolled")
    points_cost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority_cost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority_weight: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    preferences_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    refunded_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_run_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class QrSession(Base):
    """In-activity YYB QR binding session (never used for global login)."""

    __tablename__ = "qr_sessions"
    __table_args__ = (Index("idx_qr_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    endpoint_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    upstream_session_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 'waiting' | 'scanned' | 'confirmed' | 'expired' | 'cancelled' | 'failed'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="waiting")
    external_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expires_at: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    updated_at: Mapped[str] = mapped_column(
        String(64), nullable=False, default=utc_iso, onupdate=utc_iso
    )


class RuntimeJob(Base):
    __tablename__ = "runtime_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="qinglong")
    endpoint_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="SET NULL"), nullable=True
    )
    cron_expr: Mapped[str] = mapped_column(String(64), nullable=False, default="0 9 * * *")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="standby")
    last_run_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_run_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class JobLog(Base):
    __tablename__ = "job_logs"
    __table_args__ = (
        Index("idx_job_logs_id", "id"),
        Index("idx_job_logs_job_id", "job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("runtime_jobs.id", ondelete="SET NULL"), nullable=True
    )
    job_key: Mapped[str] = mapped_column(String(128), nullable=False, default="system")
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="runtime")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class TaskRun(Base):
    __tablename__ = "task_runs"
    __table_args__ = (
        Index("idx_task_runs_job_key", "job_key"),
        Index("idx_task_runs_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("runtime_jobs.id", ondelete="SET NULL"), nullable=True
    )
    job_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    endpoint_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_endpoints.id", ondelete="SET NULL"), nullable=True
    )
    # 'schedule' | 'manual' | 'system'
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False, default="schedule")
    triggered_by: Mapped[str] = mapped_column(String(120), nullable=False, default="scheduler")
    started_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
    finished_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 'running' | 'success' | 'failed' | 'skipped'
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    error_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("idx_audit_action", "action"),
        Index("idx_audit_request_id", "request_id"),
        Index("idx_audit_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operator_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    operator_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    target_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    before_summary: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    after_summary: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)


class Announcement(Base):
    __tablename__ = "announcements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    published_at: Mapped[str] = mapped_column(String(64), nullable=False, default=utc_iso)
