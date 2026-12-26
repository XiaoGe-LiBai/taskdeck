"""VIP level definitions, UTC Z expiry logic, slot calculations, and floor discounts."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.db import UTC, utc_iso, utc_now

if TYPE_CHECKING:
    from app.models import User

MAX_LEVEL = 2

DEFAULT_VIP_CONFIG: dict[int, dict[str, Any]] = {
    0: {
        "key": "normal",
        "code": "MEMBER",
        "name": "普通会员",
        "slots": 0,
        "pay_bps": 10000,
        "signin_mult": 1.0,
        "days": 0,
        "price": 0,
    },
    1: {
        "key": "senior",
        "code": "ACTIVE PRO",
        "name": "高级会员",
        "slots": 3,
        "pay_bps": 9500,
        "signin_mult": 1.25,
        "days": 30,
        "price": 1990,
    },
    2: {
        "key": "supreme",
        "code": "SUPREME",
        "name": "至尊会员",
        "slots": 10,
        "pay_bps": 9000,
        "signin_mult": 1.5,
        "days": 365,
        "price": 14900,
    },
}

DEFAULT_PERMANENT_SLOT_PRICE = 990
DEFAULT_PERMANENT_SLOT_GRANT = 1


def parse_utc_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        if cleaned.endswith(("Z", "z")):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


parse_iso = parse_utc_iso


def _read_setting_int(db: Session, key: str, default: int) -> int:
    from app.models import SystemSetting

    row = db.get(SystemSetting, key)
    if not row:
        return default
    try:
        return int(row.value)
    except (ValueError, TypeError):
        return default


def _read_setting_float(db: Session, key: str, default: float) -> float:
    from app.models import SystemSetting

    row = db.get(SystemSetting, key)
    if not row:
        return default
    try:
        return float(row.value)
    except (ValueError, TypeError):
        return default


def vip_meta(level: int, db: Session | None = None) -> dict[str, Any]:
    lvl = max(0, min(int(level or 0), MAX_LEVEL))
    meta = copy.deepcopy(DEFAULT_VIP_CONFIG[lvl])
    if db is not None and lvl in (1, 2):
        prefix = f"vip{lvl}_"
        meta["days"] = max(1, _read_setting_int(db, f"{prefix}days", int(meta["days"])))
        meta["price"] = max(0, _read_setting_int(db, f"{prefix}price", int(meta["price"])))
        meta["signin_mult"] = max(
            1.0, _read_setting_float(db, f"{prefix}signin_mult", float(meta["signin_mult"]))
        )
        meta["pay_bps"] = max(
            100, min(10000, _read_setting_int(db, f"{prefix}pay_bps", int(meta["pay_bps"])))
        )
        meta["slots"] = max(0, _read_setting_int(db, f"{prefix}slots", int(meta["slots"])))
    return meta


def effective_level(
    user_or_level: User | int,
    vip_expire: str | None = None,
    *,
    now: datetime | None = None,
) -> int:
    if hasattr(user_or_level, "vip_level"):
        lvl = int(getattr(user_or_level, "vip_level", 0) or 0)
        exp_raw = getattr(user_or_level, "vip_expire", None)
    else:
        lvl = int(user_or_level or 0)
        exp_raw = vip_expire

    if lvl <= 0:
        return 0
    exp = parse_utc_iso(exp_raw)
    cur_now = now or utc_now()
    if exp is not None and exp <= cur_now:
        return 0
    return min(lvl, MAX_LEVEL)


def vip_slot_bonus(level: int, db: Session | None = None) -> int:
    return int(vip_meta(level, db=db)["slots"])


def effective_slots(user: User, db: Session | None = None) -> int:
    lvl = effective_level(user)
    return max(0, int(user.slot_total or 0)) + vip_slot_bonus(lvl, db=db)


def calc_checkin_reward(base: int, streak: int, mult: float) -> int:
    total = Decimal(max(0, int(base)) + max(0, int(streak))) * Decimal(str(mult))
    return max(0, int(total.to_integral_value(rounding=ROUND_FLOOR)))


def apply_activity_discount(points_cost: int, pay_bps: int) -> int:
    cost = int(points_cost or 0)
    if cost <= 0:
        return 0
    bps = max(0, min(10000, int(pay_bps)))
    return max(1, (cost * bps) // 10000)


def apply_product_discount(list_price: int, level: int, db: Session | None = None) -> int:
    pay_bps = int(vip_meta(level, db=db)["pay_bps"])
    return apply_activity_discount(list_price, pay_bps)


apply_discount = apply_product_discount


def extend_vip(user: User, level: int, days: int, *, now: datetime | None = None) -> str:
    cur_now = now or utc_now()
    cur_eff = effective_level(user, now=cur_now)
    cur_exp = parse_utc_iso(user.vip_expire)
    start = cur_exp if (cur_eff > 0 and cur_exp is not None and cur_exp > cur_now) else cur_now
    new_exp = utc_iso(start + timedelta(days=max(1, int(days))))
    target_lvl = max(0, min(int(level), MAX_LEVEL))
    user.vip_level = max(cur_eff, target_lvl)
    user.vip_expire = new_exp
    return new_exp


def level_for_days(days: int, db: Session | None = None) -> int:
    vip2_days = int(vip_meta(2, db=db)["days"])
    vip1_days = int(vip_meta(1, db=db)["days"])
    if days >= vip2_days:
        return 2
    if days >= min(7, vip1_days):
        return 1
    return 0


def remaining_days(expire_str: str | None) -> int:
    exp = parse_utc_iso(expire_str)
    if not exp:
        return 0
    delta = (exp - utc_now()).total_seconds()
    return max(0, int(delta // 86400))
