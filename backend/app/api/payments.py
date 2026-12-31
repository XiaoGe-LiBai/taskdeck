"""Reserved payment callback endpoints with idempotent state transition."""
from __future__ import annotations

import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, Path
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.models import Order
from app.schemas.payments import PaymentCallbackPayload, PaymentCallbackResponse
from app.services.ledger import credit_points, get_setting_str

router = APIRouter(prefix="/payments", tags=["payments"])

_ALLOWED_PROVIDERS = frozenset({"epay", "alipay", "mock"})


def _verify_signature(db: Session, provider: str, payload: PaymentCallbackPayload) -> None:
    if provider == "mock":
        if not get_settings().debug:
            raise AppError(403, "PAYMENT_MOCK_DISABLED", "当前环境未启用模拟支付回调")
        return
    secret = get_setting_str(db, f"payment_{provider}_secret", "").strip()
    if not secret:
        raise AppError(
            503,
            "PAYMENT_PROVIDER_NOT_CONFIGURED",
            f"支付渠道 {provider} 回调密钥尚未配置",
        )
    canonical = f"{payload.order_no}:{payload.external_trade_no}:{payload.status}:{payload.amount_cents}"
    expected = hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not payload.signature or not hmac.compare_digest(payload.signature.strip(), expected):
        raise AppError(403, "PAYMENT_SIGNATURE_INVALID", "支付回调签名校验失败")


@router.post(
    "/callback/{provider}",
    response_model=PaymentCallbackResponse,
    operation_id="paymentCallback",
    deprecated=True,
    include_in_schema=False,
)
def payment_callback(
    payload: PaymentCallbackPayload,
    provider: str = Path(..., pattern=r"^(epay|alipay|mock)$"),
    db: Session = Depends(get_db),
) -> PaymentCallbackResponse:
    if provider not in _ALLOWED_PROVIDERS:
        raise AppError(400, "PAYMENT_PROVIDER_INVALID", "不支持的支付渠道")

    _verify_signature(db, provider, payload)

    with atomic_write_tx(db):
        order = db.scalar(select(Order).where(Order.order_no == payload.order_no))
        if not order:
            raise AppError(404, "ORDER_NOT_FOUND", "订单不存在")

        if order.provider != provider:
            raise AppError(400, "PAYMENT_PROVIDER_MISMATCH", "支付渠道与订单不匹配")

        if payload.status == "paid" and int(payload.amount_cents) != int(order.amount_cents):
            raise AppError(400, "PAYMENT_AMOUNT_MISMATCH", "支付金额与订单不一致")

        if order.status == "paid":
            return PaymentCallbackResponse(
                ok=True,
                order_no=order.order_no,
                status=order.status,
                message="订单已完成处理（幂等返回）",
            )

        now_ts = utc_iso()
        callback_json = json.dumps(payload.raw or payload.model_dump(), ensure_ascii=False)
        where_clauses = [
            Order.id == order.id,
            Order.status == "pending",
            Order.provider == provider,
        ]
        if payload.status == "paid":
            where_clauses.append(Order.amount_cents == int(payload.amount_cents))
        res = db.execute(
            update(Order)
            .where(*where_clauses)
            .values(
                status=payload.status,
                external_trade_no=payload.external_trade_no,
                callback_payload=callback_json,
                paid_at=now_ts if payload.status == "paid" else None,
                updated_at=now_ts,
            )
        )
        if res.rowcount != 1:
            db.refresh(order)
            return PaymentCallbackResponse(
                ok=True,
                order_no=order.order_no,
                status=order.status,
                message="订单状态未变更（幂等返回）",
            )

        if payload.status == "paid" and int(order.points_amount or 0) > 0:
            credit_points(
                db,
                order.user_id,
                int(order.points_amount),
                "purchase",
                ref_id=f"order:{order.order_no}",
                op_label=f"payment:{provider}",
                idempotency_key=f"order:{order.order_no}",
                note=f"支付回调入账 ({provider} / {payload.external_trade_no})",
            )

        db.refresh(order)
        return PaymentCallbackResponse(
            ok=True,
            order_no=order.order_no,
            status=order.status,
            message="回调处理完成",
        )
