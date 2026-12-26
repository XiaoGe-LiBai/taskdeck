"""Payment order and callback schemas."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_no: str
    user_id: int
    product_id: int | None = None
    provider: Literal["points", "epay", "alipay", "mock"]
    amount_cents: int
    points_amount: int
    status: Literal["pending", "paid", "failed", "cancelled", "refunded"]
    external_trade_no: str | None = None
    paid_at: str | None = None
    created_at: str
    updated_at: str


class PaymentCallbackPayload(BaseModel):
    order_no: str = Field(..., min_length=1, max_length=64)
    external_trade_no: str = Field(..., min_length=1, max_length=128)
    status: Literal["paid", "failed", "cancelled", "refunded"]
    amount_cents: int = Field(default=0, ge=0)
    signature: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)


class PaymentCallbackResponse(BaseModel):
    ok: bool = True
    order_no: str
    status: str
    message: str
