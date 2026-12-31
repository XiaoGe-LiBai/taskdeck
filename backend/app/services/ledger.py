"""Atomic ledger, slot, admission, economy settings, and audit log primitives."""
from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import case, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.util import identity_key

from app.core.crypto import hash_card_code
from app.core.db import utc_iso, utc_now
from app.core.errors import AppError, get_request_id
from app.core.redact import redact_obj, redact_text
from app.models import (
    AuditLog,
    Card,
    EmailWhitelist,
    InviteCode,
    JobLog,
    PointsTransaction,
    ProjectEnrollment,
    SystemSetting,
    User,
)
from app.services.vip import parse_utc_iso

_SENSITIVE_AUDIT_MARKERS: tuple[str, ...] = (
    "password",
    "secret",
    "token",
    "_enc",
    "code_hash",
    "temporary_password",
)


# ---------------------------------------------------------------------------
# System Settings Loaders
# ---------------------------------------------------------------------------


def get_setting_str(db: Session, key: str, default: str = "") -> str:
    row = db.get(SystemSetting, key)
    if not row or row.value is None:
        return default
    return str(row.value)


def get_setting_int(db: Session, key: str, default: int) -> int:
    row = db.get(SystemSetting, key)
    if not row:
        return default
    try:
        return int(row.value)
    except (ValueError, TypeError):
        return default


def get_setting_float(db: Session, key: str, default: float) -> float:
    row = db.get(SystemSetting, key)
    if not row:
        return default
    try:
        return float(row.value)
    except (ValueError, TypeError):
        return default


def get_setting_json(db: Session, key: str, default: Any) -> Any:
    row = db.get(SystemSetting, key)
    if not row or not row.value:
        return default
    try:
        return json.loads(row.value)
    except (ValueError, TypeError):
        return default


def _normalize_int_list(raw: Any, fallback: list[int], allow_negative: bool = False) -> list[int]:
    if not isinstance(raw, list) or not raw:
        return list(fallback)
    out: list[int] = []
    for item in raw:
        if isinstance(item, bool):
            continue
        try:
            val = int(item)
        except (ValueError, TypeError):
            continue
        out.append(val if allow_negative else max(0, val))
    return out if out else list(fallback)


def get_economy_settings(db: Session) -> dict[str, Any]:
    streak_default = [0, 0, 20, 30, 50, 80, 120]
    surprise_default = [-50, -35, 0, 35, 50, 70]
    return {
        "checkin_base_reward": max(0, get_setting_int(db, "checkin_base_reward", 100)),
        "checkin_streak_bonuses": _normalize_int_list(
            get_setting_json(db, "checkin_streak_bonuses", streak_default),
            streak_default,
        ),
        "checkin_surprise_pool": _normalize_int_list(
            get_setting_json(db, "checkin_surprise_pool", surprise_default),
            surprise_default,
            allow_negative=True,
        ),
        "lucky_flip_daily_limit": max(0, get_setting_int(db, "lucky_flip_daily_limit", 3)),
        "lucky_flip_cooldown_seconds": max(
            0, get_setting_int(db, "lucky_flip_cooldown_seconds", 30)
        ),
        "lucky_flip_max_single_reward": max(
            0, get_setting_int(db, "lucky_flip_max_single_reward", 150)
        ),
        "lucky_flip_daily_cap": max(0, get_setting_int(db, "lucky_flip_daily_cap", 300)),
        "vip1_days": max(1, get_setting_int(db, "vip1_days", 30)),
        "vip1_price": max(0, get_setting_int(db, "vip1_price", 1990)),
        "vip1_signin_mult": max(1.0, get_setting_float(db, "vip1_signin_mult", 1.3)),
        "vip1_pay_bps": max(100, min(10000, get_setting_int(db, "vip1_pay_bps", 9500))),
        "vip1_slots": max(0, get_setting_int(db, "vip1_slots", 3)),
        "vip2_days": max(1, get_setting_int(db, "vip2_days", 365)),
        "vip2_price": max(0, get_setting_int(db, "vip2_price", 14900)),
        "vip2_signin_mult": max(1.0, get_setting_float(db, "vip2_signin_mult", 1.6)),
        "vip2_pay_bps": max(100, min(10000, get_setting_int(db, "vip2_pay_bps", 9000))),
        "vip2_slots": max(0, get_setting_int(db, "vip2_slots", 10)),
        "vip1_flip_daily_limit": max(0, get_setting_int(db, "vip1_flip_daily_limit", 4)),
        "vip2_flip_daily_limit": max(0, get_setting_int(db, "vip2_flip_daily_limit", 5)),
        "slot_price": max(0, get_setting_int(db, "slot_price", 590)),
        "default_user_slots": max(0, get_setting_int(db, "default_user_slots", 2)),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def operator_label(user: User | None) -> str:
    if user is None:
        return "system"
    nick = (user.nickname or "").strip()
    if nick:
        return f"{nick} ({user.email})"[:120]
    return (user.email or "system")[:120]


def _refresh_cached_user(db: Session, user_id: int) -> None:
    cached = db.identity_map.get(identity_key(User, (user_id,)))
    if cached is not None:
        db.refresh(cached)


# ---------------------------------------------------------------------------
# Atomic Ledger Primitives
# ---------------------------------------------------------------------------


def deduct_points(
    db: Session,
    user_id: int,
    cost: int,
    tx_type: str,
    *,
    ref_id: str | None = None,
    operator: User | None = None,
    op_label: str | None = None,
    idempotency_key: str | None = None,
    note: str = "",
    count_as_spent: bool = True,
) -> PointsTransaction:
    clean_cost = int(cost)
    if clean_cost < 0:
        raise AppError(400, "INVALID_AMOUNT", "扣减积分不能为负数")

    if idempotency_key:
        existing = db.scalar(
            select(PointsTransaction).where(PointsTransaction.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing

    if clean_cost > 0:
        values: dict[str, Any] = {"points_balance": User.points_balance - clean_cost}
        if count_as_spent:
            values["points_spent"] = User.points_spent + clean_cost
        res = db.execute(
            update(User)
            .where(User.id == user_id, User.points_balance >= clean_cost)
            .values(**values)
        )
        if res.rowcount != 1:
            raise AppError(400, "INSUFFICIENT_POINTS", "积分余额不足")

    balance_after = db.scalar(select(User.points_balance).where(User.id == user_id))
    if balance_after is None:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")

    _refresh_cached_user(db, user_id)

    tx = PointsTransaction(
        user_id=user_id,
        amount=-clean_cost,
        balance_after=int(balance_after),
        tx_type=tx_type,
        ref_id=ref_id,
        operator_id=operator.id if operator else None,
        operator_label=op_label if op_label is not None else operator_label(operator),
        idempotency_key=idempotency_key,
        note=note,
        created_at=utc_iso(),
    )
    db.add(tx)
    db.flush()
    return tx


def credit_points(
    db: Session,
    user_id: int,
    amount: int,
    tx_type: str,
    *,
    ref_id: str | None = None,
    operator: User | None = None,
    op_label: str | None = None,
    idempotency_key: str | None = None,
    note: str = "",
) -> PointsTransaction:
    clean_amount = int(amount)
    if clean_amount < 0:
        raise AppError(400, "INVALID_AMOUNT", "入账积分不能为负数")

    if idempotency_key:
        existing = db.scalar(
            select(PointsTransaction).where(PointsTransaction.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing

    if clean_amount > 0:
        res = db.execute(
            update(User)
            .where(User.id == user_id)
            .values(points_balance=User.points_balance + clean_amount)
        )
        if res.rowcount != 1:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")

    balance_after = db.scalar(select(User.points_balance).where(User.id == user_id))
    if balance_after is None:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")

    _refresh_cached_user(db, user_id)

    tx = PointsTransaction(
        user_id=user_id,
        amount=clean_amount,
        balance_after=int(balance_after),
        tx_type=tx_type,
        ref_id=ref_id,
        operator_id=operator.id if operator else None,
        operator_label=op_label if op_label is not None else operator_label(operator),
        idempotency_key=idempotency_key,
        note=note,
        created_at=utc_iso(),
    )
    db.add(tx)
    db.flush()
    return tx


def adjust_points_atomic(
    db: Session,
    user_id: int,
    delta: int,
    *,
    operator: User,
    note: str,
    idempotency_key: str | None = None,
) -> PointsTransaction:
    clean_delta = int(delta)
    if clean_delta == 0:
        raise AppError(400, "INVALID_DELTA", "调整积分不能为 0")
    if clean_delta > 0:
        return credit_points(
            db,
            user_id,
            clean_delta,
            "admin_adjust",
            ref_id=f"admin:{operator.id}",
            operator=operator,
            idempotency_key=idempotency_key,
            note=note,
        )
    return deduct_points(
        db,
        user_id,
        -clean_delta,
        "admin_adjust",
        ref_id=f"admin:{operator.id}",
        operator=operator,
        idempotency_key=idempotency_key,
        note=note,
        count_as_spent=False,
    )


def redeem_card_atomic(
    db: Session,
    user: User,
    raw_code: str,
    *,
    now_iso: str | None = None,
) -> tuple[Card, PointsTransaction]:
    code_hash = hash_card_code(raw_code)
    card = db.scalar(select(Card).where(Card.code_hash == code_hash))
    if not card:
        raise AppError(404, "CARD_NOT_FOUND", "卡密不存在，请核对后重试")
    if card.status == "used":
        raise AppError(409, "CARD_ALREADY_USED", "该卡密已被兑换")
    if card.status == "void":
        raise AppError(400, "CARD_VOIDED", "该卡密已作废")

    ts = now_iso or utc_iso()
    res = db.execute(
        update(Card)
        .where(Card.id == card.id, Card.status == "unused")
        .values(status="used", user_id=user.id, used_at=ts)
    )
    if res.rowcount != 1:
        raise AppError(409, "CARD_ALREADY_USED", "该卡密已被兑换")

    tx = credit_points(
        db,
        user.id,
        int(card.points_value),
        "redeem",
        ref_id=f"card:{card.id}",
        operator=user,
        note=f"兑换卡密 {card.code_mask}",
    )
    db.refresh(card)
    return card, tx


def consume_invite_code_atomic(
    db: Session,
    raw_code: str,
    *,
    now: datetime | None = None,
) -> InviteCode:
    code = raw_code.strip().upper()
    invite = db.scalar(select(InviteCode).where(InviteCode.code == code))
    if not invite:
        raise AppError(403, "AUTH_INVITE_INVALID", "邀请码无效")
    if invite.status != "active":
        raise AppError(403, "AUTH_INVITE_DISABLED", "邀请码已停用或已耗尽")
    cur_now = now or utc_now()
    if invite.expires_at:
        exp = parse_utc_iso(invite.expires_at)
        if exp is not None and exp <= cur_now:
            raise AppError(403, "AUTH_INVITE_EXPIRED", "邀请码已过期")

    res = db.execute(
        update(InviteCode)
        .where(
            InviteCode.id == invite.id,
            InviteCode.status == "active",
            or_(InviteCode.max_uses == 0, InviteCode.used_count < InviteCode.max_uses),
        )
        .values(used_count=InviteCode.used_count + 1)
    )
    if res.rowcount != 1:
        raise AppError(409, "AUTH_INVITE_EXHAUSTED", "邀请码已达到使用上限")

    db.refresh(invite)
    if invite.max_uses > 0 and invite.used_count >= invite.max_uses:
        invite.status = "exhausted"
        db.flush()
    return invite


def consume_whitelist_atomic(
    db: Session,
    email: str,
    *,
    now_iso: str | None = None,
) -> EmailWhitelist:
    norm = email.strip().lower()
    wl = db.scalar(select(EmailWhitelist).where(EmailWhitelist.email == norm))
    if not wl:
        raise AppError(403, "AUTH_ADMISSION_REQUIRED", "当前邮箱未在白名单内，请提供有效邀请码")

    ts = now_iso or utc_iso()
    res = db.execute(
        update(EmailWhitelist)
        .where(EmailWhitelist.id == wl.id, EmailWhitelist.used.is_(False))
        .values(used=True, used_at=ts)
    )
    if res.rowcount != 1:
        raise AppError(409, "WHITELIST_ALREADY_USED", "该白名单邮箱已被注册")

    db.refresh(wl)
    return wl


def allocate_slot_atomic(db: Session, user_id: int, eff_slots: int) -> int:
    res = db.execute(
        update(User)
        .where(User.id == user_id, User.slot_used < int(eff_slots))
        .values(slot_used=User.slot_used + 1)
    )
    if res.rowcount != 1:
        raise AppError(
            403,
            "SLOT_LIMIT_EXCEEDED",
            "可用托管车位不足，请解绑多余账号或扩容车位",
        )
    slot_used = db.scalar(select(User.slot_used).where(User.id == user_id))
    _refresh_cached_user(db, user_id)
    return int(slot_used or 0)


def release_slot_atomic(db: Session, user_id: int) -> int:
    db.execute(
        update(User)
        .where(User.id == user_id)
        .values(slot_used=case((User.slot_used > 0, User.slot_used - 1), else_=0))
    )
    slot_used = db.scalar(select(User.slot_used).where(User.id == user_id))
    _refresh_cached_user(db, user_id)
    return int(slot_used or 0)


def refund_enrollment_atomic(
    db: Session,
    enrollment_id: int,
    user: User,
    *,
    now_iso: str | None = None,
    project_name: str = "",
) -> tuple[int, PointsTransaction | None]:
    enrollment = db.get(ProjectEnrollment, enrollment_id)
    if not enrollment or enrollment.user_id != user.id:
        raise AppError(404, "ENROLLMENT_NOT_FOUND", "报名记录不存在")

    ts = now_iso or utc_iso()
    res = db.execute(
        update(ProjectEnrollment)
        .where(
            ProjectEnrollment.id == enrollment_id,
            ProjectEnrollment.user_id == user.id,
            ProjectEnrollment.refunded_at.is_(None),
        )
        .values(status="cancelled", refunded_at=ts, updated_at=ts)
    )
    if res.rowcount != 1:
        return 0, None

    db.refresh(enrollment)
    refund_total = max(0, int(enrollment.points_cost or 0)) + max(
        0, int(enrollment.priority_cost or 0)
    )
    if refund_total == 0:
        return 0, None

    tx = credit_points(
        db,
        user.id,
        refund_total,
        "enroll_refund",
        ref_id=f"enrollment:{enrollment_id}",
        operator=user,
        idempotency_key=f"enroll_refund:{enrollment_id}:{ts}:{secrets.token_hex(4)}",
        note=f"活动取消退分 {project_name}".strip(),
    )
    return refund_total, tx


# ---------------------------------------------------------------------------
# Audit & Job Logs
# ---------------------------------------------------------------------------


def _sanitize_value(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            lower_key = key_str.lower()
            if any(marker in lower_key for marker in _SENSITIVE_AUDIT_MARKERS):
                cleaned[key_str] = "***"
            else:
                cleaned[key_str] = _sanitize_value(v)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_value(item) for item in obj]
    return obj


def _serialize_audit_summary(obj: Any) -> str:
    if obj is None:
        return "{}"
    if isinstance(obj, str):
        return obj
    return json.dumps(_sanitize_value(obj), ensure_ascii=False)


def write_audit_log(
    db: Session,
    operator: User | None,
    action: str,
    target_type: str,
    target_id: str | int,
    before_obj: Any = None,
    after_obj: Any = None,
    *,
    request_id: str | None = None,
    op_label: str | None = None,
) -> AuditLog:
    req_id = request_id or get_request_id()
    entry = AuditLog(
        operator_id=operator.id if operator else None,
        operator_label=op_label if op_label is not None else operator_label(operator),
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        before_summary=_serialize_audit_summary(redact_obj(before_obj)),
        after_summary=_serialize_audit_summary(redact_obj(after_obj)),
        request_id=req_id,
        created_at=utc_iso(),
    )
    db.add(entry)
    db.flush()
    return entry


def record_job_log(
    db: Session,
    message: str,
    *,
    level: str = "INFO",
    channel: str = "runtime",
    job_key: str = "system",
    job_id: int | None = None,
) -> JobLog:
    row = JobLog(
        job_id=job_id,
        job_key=job_key,
        level=level,
        channel=channel,
        message=redact_text(message),
        created_at=utc_iso(),
    )
    db.add(row)
    db.flush()
    return row
