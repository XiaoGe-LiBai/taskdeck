"""Points, check-in, lucky-flip minigame, cards, and ledger schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ProductItem(BaseModel):
    id: int
    code: str
    name: str
    description: str
    product_type: Literal["vip", "slot", "membership", "pack"]
    target_vip_level: int = 0
    grant_value: int
    list_price: int
    pay_price: int
    discounted: bool
    badge: str
    status: Literal["enabled", "disabled"] = "enabled"


class MinigameStatus(BaseModel):
    daily_limit: int
    used_today: int
    remaining_plays: int
    cooldown_seconds: int
    cooldown_remaining: int
    daily_cap: int
    earned_today: int
    remaining_cap: int
    max_single_reward: int


class PointsSummaryResponse(BaseModel):
    balance: int
    spent: int
    vip_level: int
    vip_level_name: str
    vip_code: str
    vip_expire: str | None = None
    pay_bps: int
    signin_mult: float
    slot_total: int
    slot_effective: int
    slot_used: int
    over_limit: bool = False
    checked_in_today: bool
    streak_days: int
    today_reward: int | None = None
    surprise_checked_in_today: bool = False
    surprise_today_reward: int | None = None
    surprise_pool: list[int] = Field(default_factory=list)
    daily_base_reward: int
    products: list[ProductItem]
    lucky_flip: MinigameStatus


class CheckinRequest(BaseModel):
    kind: Literal["daily", "gamble"] = "daily"


class CheckinResponse(BaseModel):
    ok: bool = True
    kind: Literal["daily", "gamble"]
    date: str
    reward: int
    streak_days: int
    balance: int
    message: str


class CheckinDayItem(BaseModel):
    date: str
    checked: bool
    kind: str | None = None
    reward: int = 0
    daily_done: bool = False
    surprise_done: bool = False
    daily_reward: int | None = None
    surprise_reward: int | None = None
    is_today: bool = False


class CheckinCalendarResponse(BaseModel):
    month: str
    streak_days: int
    checked_in_today: bool
    total_days: int
    days: list[CheckinDayItem]


class LuckyFlipRequest(BaseModel):
    choice: str = Field(..., min_length=1, max_length=32)


class LuckyFlipResponse(BaseModel):
    ok: bool = True
    choice: str
    outcome: str
    reward: int
    balance: int
    remaining_plays: int
    remaining_cap: int
    cooldown_seconds: int
    message: str


class RedeemRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=64)


class RedeemResponse(BaseModel):
    ok: bool = True
    added_points: int
    balance: int
    message: str


class PurchaseRequest(BaseModel):
    product_id: int
    account_id: int | None = None


class PurchaseResponse(BaseModel):
    ok: bool = True
    product_name: str
    paid: int
    list_price: int
    balance: int
    vip_level: int
    vip_level_name: str
    vip_expire: str | None = None
    slot_total: int
    slot_effective: int
    message: str


class TransactionItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    amount: int
    balance_after: int
    tx_type: str
    type_label: str
    ref_id: str | None = None
    operator_id: int | None = None
    operator_label: str
    note: str
    created_at: str


class TransactionListResponse(BaseModel):
    items: list[TransactionItem]
    total: int
    page: int
    size: int
