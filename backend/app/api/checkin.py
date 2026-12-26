"""Daily check-in (math.floor VIP mult) & non-negative surprise check-in endpoints."""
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
from app.models import CheckinRecord, User
from app.schemas.points import (
    CheckinCalendarResponse,
    CheckinDayItem,
    CheckinRequest,
    CheckinResponse,
)
from app.services.ledger import (
    credit_points,
    get_economy_settings,
    record_job_log,
)
from app.services.vip import calc_checkin_reward, effective_level, vip_meta

router = APIRouter(prefix="/points", tags=["checkin"])


def compute_streak(db: Session, user_id: int, today: str | None = None) -> int:
    today_val = today or shanghai_today()
    dates = set(
        db.scalars(select(CheckinRecord.date).where(CheckinRecord.user_id == user_id)).all()
    )
    cursor = date.fromisoformat(today_val)
    if today_val not in dates:
        cursor -= timedelta(days=1)
    streak = 0
    while cursor.isoformat() in dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


@router.post("/check-in", response_model=CheckinResponse, operation_id="performCheckIn")
def perform_check_in(
    payload: CheckinRequest | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CheckinResponse:
    kind = payload.kind if payload else "daily"
    today_val = shanghai_today()

    with atomic_write_tx(db):
        existing = db.scalar(
            select(CheckinRecord).where(
                CheckinRecord.user_id == user.id,
                CheckinRecord.date == today_val,
            )
        )
        if existing is not None:
            raise AppError(409, "CHECKIN_ALREADY_DONE", "今日已完成签到，明日再来吧")

        econ = get_economy_settings(db)
        streak = compute_streak(db, user.id, today_val) + 1

        if kind == "gamble":
            pool = econ["checkin_surprise_pool"] or [0, 0, 50, 100, 150, 200]
            reward = max(0, int(secrets.choice(pool)))
            tx_type = "gamble_check_in"
            note = f"惊喜签到 ({today_val})"
        else:
            base = int(econ["checkin_base_reward"])
            bonuses: list[int] = econ["checkin_streak_bonuses"]
            streak_bonus = bonuses[min(streak - 1, len(bonuses) - 1)] if bonuses else 0
            lvl = effective_level(user)
            mult = float(vip_meta(lvl, db=db)["signin_mult"])
            reward = calc_checkin_reward(base, streak_bonus, mult)
            tx_type = "daily_check_in"
            note = f"每日签到 · 连签第 {streak} 天"

        rec = CheckinRecord(
            user_id=user.id,
            date=today_val,
            kind=kind,
            reward=reward,
            created_at=utc_iso(),
        )
        db.add(rec)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(409, "CHECKIN_ALREADY_DONE", "今日已完成签到，明日再来吧") from exc

        tx = credit_points(
            db,
            user.id,
            reward,
            tx_type,
            ref_id=f"checkin:{today_val}",
            operator=user,
            idempotency_key=f"checkin:{user.id}:{today_val}",
            note=note,
        )
        record_job_log(
            db,
            f"[{user.nickname or user.email}] 完成{'惊喜' if kind == 'gamble' else '每日'}签到，积分变动 +{reward / 100:.2f}",
            level="OK",
            channel="member",
            job_key="member.checkin",
        )
        return CheckinResponse(
            ok=True,
            kind=kind,
            date=today_val,
            reward=reward,
            streak_days=streak,
            balance=tx.balance_after,
            message=f"签到成功，获得 {reward / 100:.2f} 积分",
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
    now = shanghai_now()
    ym = month or now.strftime("%Y-%m")
    year, mon = map(int, ym.split("-"))
    _, num_days = calendar.monthrange(year, mon)
    records = db.scalars(
        select(CheckinRecord).where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date.like(f"{ym}-%"),
        )
    ).all()
    rec_map = {r.date: r for r in records}
    days: list[CheckinDayItem] = []
    for d in range(1, num_days + 1):
        ds = f"{ym}-{d:02d}"
        rec = rec_map.get(ds)
        days.append(
            CheckinDayItem(
                date=ds,
                checked=rec is not None,
                kind=rec.kind if rec else None,
                reward=rec.reward if rec else 0,
            )
        )
    total_days = (
        db.scalar(select(func.count(CheckinRecord.id)).where(CheckinRecord.user_id == user.id))
        or 0
    )
    today_val = shanghai_today()
    today_rec = db.scalar(
        select(CheckinRecord.id).where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date == today_val,
        )
    )
    return CheckinCalendarResponse(
        month=ym,
        streak_days=compute_streak(db, user.id, today_val),
        checked_in_today=today_rec is not None,
        total_days=int(total_days),
        days=days,
    )
