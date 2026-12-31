"""Daily check-in & surprise check-in (mutually exclusive per day: 二选一), plus real calendar API."""
from __future__ import annotations

import calendar
import secrets
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, shanghai_now, shanghai_today, utc_iso
from app.core.errors import AppError
from app.deps import get_current_user
from app.models import CheckinRecord, PointsTransaction, User
from app.schemas.points import (
    CheckinCalendarResponse,
    CheckinDayItem,
    CheckinRequest,
    CheckinResponse,
)
from app.services.ledger import (
    credit_points,
    get_economy_settings,
)
from app.services.vip import calc_checkin_reward, effective_level, vip_meta

router = APIRouter(prefix="/points", tags=["checkin"])
calendar_alias_router = APIRouter(prefix="/checkin", tags=["checkin"])


def compute_streak(db: Session, user_id: int, today: str | None = None) -> int:
    """Compute consecutive check-in streak (daily or surprise counts as a day)."""
    today_val = today or shanghai_today()
    dates = set(
        db.scalars(
            select(CheckinRecord.date).where(CheckinRecord.user_id == user_id)
        ).all()
    )
    cursor = date.fromisoformat(today_val)
    if today_val not in dates:
        cursor -= timedelta(days=1)
    streak = 0
    while cursor.isoformat() in dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _apply_surprise_delta(
    db: Session,
    user: User,
    raw_reward: int,
    *,
    today_val: str,
) -> tuple[int, int]:
    """Apply signed surprise reward with balance floor guard (>= 0). Returns (actual_delta, balance_after)."""
    fresh_user = db.get(User, user.id)
    if fresh_user is None:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")
    cur_balance = max(0, int(fresh_user.points_balance or 0))
    if raw_reward < 0:
        actual_delta = max(-cur_balance, raw_reward)
    else:
        actual_delta = raw_reward

    new_balance = cur_balance + actual_delta
    fresh_user.points_balance = new_balance
    from app.services.ledger import operator_label

    tx = PointsTransaction(
        user_id=fresh_user.id,
        amount=actual_delta,
        balance_after=new_balance,
        tx_type="checkin_surprise",
        ref_id=f"checkin:{today_val}:gamble",
        operator_id=fresh_user.id,
        operator_label=operator_label(fresh_user),
        idempotency_key=f"checkin:{fresh_user.id}:{today_val}:gamble",
        note=f"惊喜签到 ({today_val})"
        + ("（余额兜底）" if raw_reward < 0 and actual_delta > raw_reward else ""),
        created_at=utc_iso(),
    )
    db.add(tx)
    db.flush()
    return actual_delta, new_balance


@router.post("/check-in", response_model=CheckinResponse, operation_id="performCheckIn")
def perform_check_in(
    payload: CheckinRequest | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CheckinResponse:
    kind = payload.kind if payload else "daily"
    today_val = shanghai_today()

    with atomic_write_tx(db):
        # Daily and surprise check-in are mutually exclusive per Asia/Shanghai business day (二选一).
        existing_any = db.scalar(
            select(CheckinRecord).where(
                CheckinRecord.user_id == user.id,
                CheckinRecord.date == today_val,
            )
        )
        if existing_any is not None:
            raise AppError(
                409,
                "CHECKIN_ALREADY_DONE",
                "今日已完成签到（每日仅限日常签到与惊喜签到二选一），明日再来吧",
            )

        econ = get_economy_settings(db)
        streak = compute_streak(db, user.id, today_val) + 1

        if kind == "gamble":
            pool = econ["checkin_surprise_pool"] or [-50, -35, 0, 35, 50, 70]
            raw_reward = int(secrets.choice(pool))
            rec = CheckinRecord(
                user_id=user.id,
                date=today_val,
                kind="gamble",
                reward=0,
                created_at=utc_iso(),
            )
            db.add(rec)
            try:
                db.flush()
            except IntegrityError as exc:
                raise AppError(
                    409,
                    "CHECKIN_ALREADY_DONE",
                    "今日已完成签到（每日仅限日常签到与惊喜签到二选一），明日再来吧",
                ) from exc

            actual_delta, balance_after = _apply_surprise_delta(
                db, user, raw_reward, today_val=today_val
            )
            rec.reward = actual_delta
            db.flush()

            if actual_delta > 0:
                msg = f"惊喜签到手气不错，获得 +{actual_delta / 100:.2f} 积分"
            elif actual_delta < 0:
                msg = f"惊喜签到抽中 {actual_delta / 100:.2f} 积分（已扣除）"
            elif raw_reward < 0:
                msg = "惊喜签到抽中扣分项，当前余额不足已按 0 兜底"
            else:
                msg = "惊喜签到抽中 0.00 积分，明天再战"

            return CheckinResponse(
                ok=True,
                kind="gamble",
                date=today_val,
                reward=actual_delta,
                streak_days=streak,
                balance=balance_after,
                message=msg,
            )

        # Daily stable check-in
        base = int(econ["checkin_base_reward"])
        bonuses: list[int] = econ["checkin_streak_bonuses"]
        streak_bonus = bonuses[min(streak - 1, len(bonuses) - 1)] if bonuses else 0
        lvl = effective_level(user)
        mult = float(vip_meta(lvl, db=db)["signin_mult"])
        reward = calc_checkin_reward(base, streak_bonus, mult)

        rec = CheckinRecord(
            user_id=user.id,
            date=today_val,
            kind="daily",
            reward=reward,
            created_at=utc_iso(),
        )
        db.add(rec)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(
                409,
                "CHECKIN_ALREADY_DONE",
                "今日已完成签到（每日仅限日常签到与惊喜签到二选一），明日再来吧",
            ) from exc

        tx = credit_points(
            db,
            user.id,
            reward,
            "checkin_daily",
            ref_id=f"checkin:{today_val}:daily",
            operator=user,
            idempotency_key=f"checkin:{user.id}:{today_val}:daily",
            note=f"日常签到 · 连签第 {streak} 天",
        )
        return CheckinResponse(
            ok=True,
            kind="daily",
            date=today_val,
            reward=reward,
            streak_days=streak,
            balance=tx.balance_after,
            message=f"日常签到成功，获得 +{reward / 100:.2f} 积分",
        )


def _build_calendar_response(
    db: Session,
    user: User,
    month: str | None,
) -> CheckinCalendarResponse:
    now = shanghai_now()
    today_val = now.strftime("%Y-%m-%d")
    ym = month or now.strftime("%Y-%m")
    year, mon = map(int, ym.split("-"))
    _, num_days = calendar.monthrange(year, mon)
    records = db.scalars(
        select(CheckinRecord)
        .where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date.like(f"{ym}-%"),
        )
        .order_by(CheckinRecord.id.asc())
    ).all()
    rec_map: dict[str, list[CheckinRecord]] = {}
    for r in records:
        rec_map.setdefault(r.date, []).append(r)

    days: list[CheckinDayItem] = []
    for d in range(1, num_days + 1):
        ds = f"{ym}-{d:02d}"
        day_recs = rec_map.get(ds, [])
        daily_rec = next((r for r in day_recs if r.kind == "daily"), None)
        surprise_rec = next((r for r in day_recs if r.kind == "gamble"), None)
        if not day_recs:
            days.append(
                CheckinDayItem(
                    date=ds,
                    checked=False,
                    kind=None,
                    reward=0,
                    daily_done=False,
                    surprise_done=False,
                    daily_reward=None,
                    surprise_reward=None,
                    is_today=(ds == today_val),
                )
            )
        else:
            primary = daily_rec or surprise_rec or day_recs[0]
            total_reward = sum(int(r.reward or 0) for r in day_recs)
            days.append(
                CheckinDayItem(
                    date=ds,
                    checked=True,
                    kind=primary.kind,
                    reward=total_reward,
                    daily_done=daily_rec is not None,
                    surprise_done=surprise_rec is not None,
                    daily_reward=int(daily_rec.reward) if daily_rec is not None else None,
                    surprise_reward=int(surprise_rec.reward) if surprise_rec is not None else None,
                    is_today=(ds == today_val),
                )
            )
    total_days = (
        db.scalar(
            select(func.count(func.distinct(CheckinRecord.date))).where(
                CheckinRecord.user_id == user.id
            )
        )
        or 0
    )
    today_any = db.scalar(
        select(CheckinRecord.id).where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date == today_val,
        )
    )
    return CheckinCalendarResponse(
        month=ym,
        streak_days=compute_streak(db, user.id, today_val),
        checked_in_today=today_any is not None,
        total_days=int(total_days),
        days=days,
    )


@router.get(
    "/check-in/calendar",
    response_model=CheckinCalendarResponse,
    operation_id="getCheckinCalendar",
)
def get_checkin_calendar(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CheckinCalendarResponse:
    return _build_calendar_response(db, user, month)


@calendar_alias_router.get(
    "/calendar",
    response_model=CheckinCalendarResponse,
    operation_id="getCheckinCalendarByMonth",
)
def get_checkin_calendar_alias(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CheckinCalendarResponse:
    return _build_calendar_response(db, user, month)
