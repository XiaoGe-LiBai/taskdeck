"""Points balance, lucky-flip minigame, card redemption, package purchase & ledger endpoints."""
from __future__ import annotations

import json
import math
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from app.api.checkin import compute_streak
from app.core.db import atomic_write_tx, get_db, shanghai_today, utc_iso, utc_now
from app.core.errors import AppError
from app.deps import get_current_user
from app.models import (
    CheckinRecord,
    MinigameRecord,
    Order,
    PointsTransaction,
    Product,
    User,
    UserBoundAccount,
)
from app.schemas.points import (
    LuckyFlipRequest,
    LuckyFlipResponse,
    MinigameStatus,
    PointsSummaryResponse,
    ProductItem,
    PurchaseRequest,
    PurchaseResponse,
    RedeemRequest,
    RedeemResponse,
    TransactionItem,
    TransactionListResponse,
)
from app.services.ledger import (
    credit_points,
    deduct_points,
    get_economy_settings,
    record_job_log,
    redeem_card_atomic,
)
from app.services.vip import (
    apply_product_discount,
    effective_level,
    effective_slots,
    extend_vip,
    level_for_days,
    parse_utc_iso,
    vip_meta,
)

router = APIRouter(prefix="/points", tags=["points"])
products_alias_router = APIRouter(tags=["points"])

TX_TYPE_LABELS: dict[str, str] = {
    "checkin_daily": "日常签到",
    "checkin_surprise": "惊喜签到",
    "daily_check_in": "日常签到",
    "gamble_check_in": "惊喜签到",
    "lucky_flip": "幸运翻牌",
    "redeem": "卡密兑换",
    "purchase": "通行证/扩容购买",
    "enroll": "活动报名消耗",
    "enroll_priority": "活动优先权消耗",
    "enroll_refund": "活动取消退分",
    "activity_reward": "活动开奖奖励",
    "register_bonus": "新用户注册奖励",
    "admin_adjust": "系统调整",
    "invite_reward": "邀请返利",
}

_LUCKY_FLIP_POOL: tuple[int, ...] = (0, 20, 40, 60, 100, 150)


def _build_products(db: Session, level: int) -> list[ProductItem]:
    rows = db.scalars(
        select(Product)
        .where(Product.status == "enabled")
        .order_by(Product.sort_order, Product.id)
    ).all()
    items: list[ProductItem] = []
    for p in rows:
        list_price = int(p.points_price)
        pay_price = (
            apply_product_discount(list_price, level, db=db)
            if p.product_type in ("vip", "membership")
            else list_price
        )
        items.append(
            ProductItem(
                id=p.id,
                code=p.code,
                name=p.name,
                description=p.description,
                product_type=p.product_type,  # type: ignore[arg-type]
                target_vip_level=int(p.target_vip_level or 0),
                grant_value=p.grant_value,
                list_price=list_price,
                pay_price=pay_price,
                discounted=pay_price < list_price,
                badge=p.badge,
                status=p.status,  # type: ignore[arg-type]
            )
        )
    return items


def _effective_flip_daily_limit(econ: dict[str, object], vip_level: int) -> int:
    if vip_level >= 2:
        return int(econ.get("vip2_flip_daily_limit", 5))  # type: ignore[arg-type]
    if vip_level == 1:
        return int(econ.get("vip1_flip_daily_limit", 4))  # type: ignore[arg-type]
    return int(econ["lucky_flip_daily_limit"])  # type: ignore[arg-type]


def _lucky_flip_status(
    db: Session,
    user_id: int,
    econ: dict[str, object],
    today_val: str | None = None,
    *,
    vip_level: int = 0,
) -> MinigameStatus:
    today_str = today_val or shanghai_today()
    daily_limit = _effective_flip_daily_limit(econ, vip_level)
    cooldown_seconds = int(econ["lucky_flip_cooldown_seconds"])  # type: ignore[arg-type]
    max_single_reward = int(econ["lucky_flip_max_single_reward"])  # type: ignore[arg-type]
    daily_cap = int(econ["lucky_flip_daily_cap"])  # type: ignore[arg-type]

    today_rows = db.scalars(
        select(MinigameRecord)
        .where(
            MinigameRecord.user_id == user_id,
            MinigameRecord.game_type == "lucky_flip",
            MinigameRecord.date == today_str,
        )
        .order_by(desc(MinigameRecord.id))
    ).all()

    used_today = len(today_rows)
    earned_today = sum(max(0, int(r.reward)) for r in today_rows)
    cooldown_remaining = 0
    if today_rows and cooldown_seconds > 0:
        last_dt = parse_utc_iso(today_rows[0].created_at)
        if last_dt is not None:
            elapsed = (utc_now() - last_dt).total_seconds()
            if elapsed < cooldown_seconds:
                cooldown_remaining = max(1, int(math.ceil(cooldown_seconds - elapsed)))

    return MinigameStatus(
        daily_limit=daily_limit,
        used_today=used_today,
        remaining_plays=max(0, daily_limit - used_today),
        cooldown_seconds=cooldown_seconds,
        cooldown_remaining=cooldown_remaining,
        daily_cap=daily_cap,
        earned_today=earned_today,
        remaining_cap=max(0, daily_cap - earned_today),
        max_single_reward=max_single_reward,
    )


@products_alias_router.get(
    "/products",
    response_model=list[ProductItem],
    operation_id="listPublicProducts",
)
def list_public_products(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ProductItem]:
    lvl = effective_level(user)
    return _build_products(db, lvl)


@router.get("/summary", response_model=PointsSummaryResponse, operation_id="getPointsSummary")
def get_summary(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PointsSummaryResponse:
    lvl = effective_level(user)
    meta = vip_meta(lvl, db=db)
    econ = get_economy_settings(db)
    today_val = shanghai_today()
    today_recs = db.scalars(
        select(CheckinRecord).where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date == today_val,
        )
    ).all()
    daily_rec = next((r for r in today_recs if r.kind == "daily"), None)
    surprise_rec = next((r for r in today_recs if r.kind == "gamble"), None)
    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))
    return PointsSummaryResponse(
        balance=int(user.points_balance or 0),
        spent=int(user.points_spent or 0),
        vip_level=lvl,
        vip_level_name=str(meta["name"]),
        vip_code=str(meta["code"]),
        vip_expire=user.vip_expire,
        pay_bps=int(meta["pay_bps"]),
        signin_mult=float(meta["signin_mult"]),
        slot_total=int(user.slot_total or 0),
        slot_effective=slot_eff,
        slot_used=slot_used,
        over_limit=slot_used > slot_eff,
        checked_in_today=daily_rec is not None,
        streak_days=compute_streak(db, user.id, today_val),
        today_reward=daily_rec.reward if daily_rec else None,
        surprise_checked_in_today=surprise_rec is not None,
        surprise_today_reward=surprise_rec.reward if surprise_rec else None,
        surprise_pool=[int(x) for x in econ["checkin_surprise_pool"]],
        daily_base_reward=int(econ["checkin_base_reward"]),
        products=_build_products(db, lvl),
        lucky_flip=_lucky_flip_status(db, user.id, econ, today_val, vip_level=lvl),
    )


@router.post(
    "/minigames/lucky-flip",
    response_model=LuckyFlipResponse,
    operation_id="playLuckyFlip",
)
def play_lucky_flip(
    payload: LuckyFlipRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LuckyFlipResponse:
    choice = payload.choice.strip()
    today_val = shanghai_today()

    with atomic_write_tx(db):
        econ = get_economy_settings(db)
        lvl = effective_level(user)
        daily_limit = _effective_flip_daily_limit(econ, lvl)
        cooldown_seconds = int(econ["lucky_flip_cooldown_seconds"])
        max_single = int(econ["lucky_flip_max_single_reward"])
        daily_cap = int(econ["lucky_flip_daily_cap"])

        today_rows = db.scalars(
            select(MinigameRecord)
            .where(
                MinigameRecord.user_id == user.id,
                MinigameRecord.game_type == "lucky_flip",
                MinigameRecord.date == today_val,
            )
            .order_by(desc(MinigameRecord.id))
        ).all()

        if today_rows and cooldown_seconds > 0:
            last_dt = parse_utc_iso(today_rows[0].created_at)
            if last_dt is not None:
                elapsed = (utc_now() - last_dt).total_seconds()
                if elapsed < cooldown_seconds:
                    retry_after = max(1, int(math.ceil(cooldown_seconds - elapsed)))
                    raise AppError(
                        429,
                        "MINIGAME_COOLDOWN",
                        f"翻牌冷却中，请在 {retry_after} 秒后再试",
                        headers={"Retry-After": str(retry_after)},
                    )

        used_today = len(today_rows)
        if used_today >= daily_limit:
            raise AppError(400, "MINIGAME_DAILY_LIMIT", "今日幸运翻牌次数已用完")

        earned_today = sum(max(0, int(r.reward)) for r in today_rows)
        remaining_cap = max(0, daily_cap - earned_today)
        if remaining_cap <= 0:
            raise AppError(400, "MINIGAME_DAILY_CAP", "今日幸运翻牌奖励已达到上限")

        cap_limit = min(max_single, remaining_cap)
        candidates = [min(val, cap_limit) for val in _LUCKY_FLIP_POOL]
        reward = max(0, int(secrets.choice(candidates))) if cap_limit > 0 else 0

        if reward >= 100:
            outcome = "jackpot"
        elif reward >= 50:
            outcome = "bonus"
        elif reward > 0:
            outcome = "small"
        else:
            outcome = "miss"

        rec = MinigameRecord(
            user_id=user.id,
            game_type="lucky_flip",
            date=today_val,
            choice=choice,
            outcome=outcome,
            reward=reward,
            created_at=utc_iso(),
        )
        db.add(rec)
        db.flush()

        if reward > 0:
            tx = credit_points(
                db,
                user.id,
                reward,
                "lucky_flip",
                ref_id=f"minigame:{rec.id}",
                operator=user,
                note=f"幸运翻牌 ({choice})",
            )
            balance = tx.balance_after
        else:
            balance = int(user.points_balance or 0)

        new_used = used_today + 1
        new_earned = earned_today + reward
        return LuckyFlipResponse(
            ok=True,
            choice=choice,
            outcome=outcome,
            reward=reward,
            balance=balance,
            remaining_plays=max(0, daily_limit - new_used),
            remaining_cap=max(0, daily_cap - new_earned),
            cooldown_seconds=cooldown_seconds,
            message=(
                f"恭喜翻出 {reward / 100:.2f} 积分"
                if reward > 0
                else "差一点就中了，再接再厉"
            ),
        )


@router.get(
    "/transactions",
    response_model=TransactionListResponse,
    operation_id="listPointTransactions",
)
def list_transactions(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TransactionListResponse:
    total = (
        db.scalar(select(func.count(PointsTransaction.id)).where(PointsTransaction.user_id == user.id))
        or 0
    )
    rows = db.scalars(
        select(PointsTransaction)
        .where(PointsTransaction.user_id == user.id)
        .order_by(desc(PointsTransaction.id))
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    return TransactionListResponse(
        items=[
            TransactionItem(
                id=r.id,
                amount=r.amount,
                balance_after=r.balance_after,
                tx_type=r.tx_type,
                type_label=TX_TYPE_LABELS.get(r.tx_type, r.tx_type),
                ref_id=r.ref_id,
                operator_id=r.operator_id,
                operator_label=r.operator_label,
                note=r.note,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=int(total),
        page=page,
        size=size,
    )


@router.post("/redeem", response_model=RedeemResponse, operation_id="redeemCard")
def redeem_card(
    payload: RedeemRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RedeemResponse:
    from app.api.notifications import push_notification
    from app.core.ratelimit import card_redeem_rate_limiter, extract_client_ip

    client_ip = extract_client_ip(request)
    rate_key = f"u:{user.id}"
    card_redeem_rate_limiter.ensure_allowed(client_ip, rate_key)
    try:
        with atomic_write_tx(db):
            card, tx = redeem_card_atomic(db, user, payload.code)
            push_notification(
                db,
                user.id,
                kind="card_redeem",
                title="卡密兑换成功",
                body=f"已成功兑换 +{card.points_value / 100:.2f} 积分，当前余额 {tx.balance_after / 100:.2f} 积分。",
                ref_id=f"card:{card.id}",
            )
            card_redeem_rate_limiter.reset(client_ip, rate_key)
            return RedeemResponse(
                ok=True,
                added_points=int(card.points_value),
                balance=tx.balance_after,
                message=f"成功兑换 {card.points_value / 100:.2f} 积分",
            )
    except AppError as exc:
        if exc.code in ("CARD_INVALID", "CARD_ALREADY_USED", "CARD_VOID", "CARD_NOT_FOUND"):
            card_redeem_rate_limiter.record_failure(client_ip, rate_key)
        raise


@router.post("/purchase", response_model=PurchaseResponse, operation_id="purchaseProduct")
def purchase_product(
    payload: PurchaseRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PurchaseResponse:
    with atomic_write_tx(db):
        product = db.get(Product, payload.product_id)
        if not product or product.status != "enabled":
            raise AppError(404, "PRODUCT_NOT_FOUND", "套餐不存在或已下架")

        lvl = effective_level(user)
        list_price = int(product.points_price)
        pay_price = (
            apply_product_discount(list_price, lvl, db=db)
            if product.product_type in ("vip", "membership")
            else list_price
        )

        account: UserBoundAccount | None = None
        if product.product_type == "membership":
            if not payload.account_id:
                raise AppError(400, "ACCOUNT_REQUIRED", "请选择要续期的托管账号")
            account = db.get(UserBoundAccount, payload.account_id)
            if not account or account.user_id != user.id:
                raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在")

        note = f"购买 {product.name}"
        if pay_price < list_price:
            note += f"（会员折扣 {pay_price / 100:.2f} / 原价 {list_price / 100:.2f}）"

        tx = deduct_points(
            db,
            user.id,
            pay_price,
            "purchase",
            ref_id=f"product:{product.id}",
            operator=user,
            note=note,
        )

        now_ts = utc_iso()
        if product.product_type == "vip":
            granted = int(product.target_vip_level or 0) or (
                level_for_days(product.grant_value, db=db) or 1
            )
            extend_vip(user, granted, product.grant_value)
            db.flush()
        elif product.product_type == "slot":
            db.execute(
                update(User)
                .where(User.id == user.id)
                .values(slot_total=User.slot_total + int(product.grant_value))
            )
            db.refresh(user)
        elif product.product_type == "membership" and account is not None:
            try:
                meta_obj = json.loads(account.meta_json or "{}")
                if not isinstance(meta_obj, dict):
                    meta_obj = {}
            except ValueError:
                meta_obj = {}
            cur_exp = parse_utc_iso(meta_obj.get("membership_expire"))
            cur_now = utc_now()
            start = cur_exp if (cur_exp and cur_exp > cur_now) else cur_now
            meta_obj["membership_expire"] = utc_iso(start + timedelta(days=int(product.grant_value)))
            account.meta_json = json.dumps(meta_obj, ensure_ascii=False)
            account.updated_at = now_ts
        elif product.product_type == "pack" and product.grant_value > 0:
            tx = credit_points(
                db,
                user.id,
                int(product.grant_value),
                "purchase",
                ref_id=f"product_pack:{product.id}",
                operator=user,
                note=f"礼包发放 {product.name}",
            )

        order_no = f"PT{secrets.token_hex(8).upper()}"
        db.add(
            Order(
                order_no=order_no,
                user_id=user.id,
                product_id=product.id,
                provider="points",
                amount_cents=0,
                points_amount=pay_price,
                status="paid",
                paid_at=now_ts,
                created_at=now_ts,
                updated_at=now_ts,
            )
        )

        new_lvl = effective_level(user)
        meta = vip_meta(new_lvl, db=db)
        slot_eff = effective_slots(user, db=db)
        record_job_log(
            db,
            f"[{user.nickname or user.email}] 购买 {product.name} · 实付 {pay_price / 100:.2f} 积分",
            level="OK",
            channel="member",
            job_key="member.purchase",
        )
        return PurchaseResponse(
            ok=True,
            product_name=product.name,
            paid=pay_price,
            list_price=list_price,
            balance=tx.balance_after,
            vip_level=new_lvl,
            vip_level_name=str(meta["name"]),
            vip_expire=user.vip_expire,
            slot_total=int(user.slot_total or 0),
            slot_effective=slot_eff,
            message=f"已成功开通 {product.name}",
        )
