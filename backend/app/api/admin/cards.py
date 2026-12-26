"""Admin card management endpoints: list, HMAC-hashed batch generate (<=500), void."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from app.core.crypto import hash_card_code, mask_card_code
from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import Card, User
from app.schemas.admin import (
    CardBatchCreateRequest,
    CardBatchCreateResponse,
    CardItem,
    CardListResponse,
)
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-cards"])


@router.get("/cards", response_model=CardListResponse, operation_id="adminListCards")
def list_cards(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
    batch_id: str | None = Query(default=None),
    channel_tag: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> CardListResponse:
    stmt = select(Card)
    count_stmt = select(func.count(Card.id))

    if status:
        stmt = stmt.where(Card.status == status)
        count_stmt = count_stmt.where(Card.status == status)
    if batch_id:
        stmt = stmt.where(Card.batch_id == batch_id)
        count_stmt = count_stmt.where(Card.batch_id == batch_id)
    if channel_tag:
        stmt = stmt.where(Card.channel_tag == channel_tag)
        count_stmt = count_stmt.where(Card.channel_tag == channel_tag)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(desc(Card.id)).offset((page - 1) * size).limit(size)
    ).all()
    return CardListResponse(
        items=[CardItem.model_validate(r) for r in rows],
        total=total,
        page=page,
        size=size,
    )


@router.post(
    "/cards/batch",
    response_model=CardBatchCreateResponse,
    status_code=201,
    operation_id="adminCreateCardBatch",
)
def create_card_batch(
    payload: CardBatchCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CardBatchCreateResponse:
    clean_prefix = "".join(ch for ch in payload.prefix.strip().upper() if ch.isalnum()) or "TD"
    batch_id = f"B{secrets.token_hex(4).upper()}"
    now_ts = utc_iso()
    plaintext_codes: list[str] = []
    cards: list[Card] = []

    with atomic_write_tx(db):
        seen_hashes: set[str] = set()
        while len(cards) < payload.count:
            raw_code = f"{clean_prefix}-{secrets.token_hex(3).upper()}-{secrets.token_hex(3).upper()}"
            code_hash = hash_card_code(raw_code)
            if code_hash in seen_hashes:
                continue
            seen_hashes.add(code_hash)
            plaintext_codes.append(raw_code)
            cards.append(
                Card(
                    code_hash=code_hash,
                    code_mask=mask_card_code(raw_code),
                    points_value=payload.points_value,
                    channel_tag=payload.channel_tag.strip(),
                    batch_id=batch_id,
                    status="unused",
                    created_by=admin.id,
                    created_at=now_ts,
                )
            )

        db.add_all(cards)
        db.flush()

        write_audit_log(
            db,
            admin,
            action="admin.card.batch_create",
            target_type="card_batch",
            target_id=batch_id,
            before_obj={},
            after_obj={
                "batch_id": batch_id,
                "count": payload.count,
                "points_value": payload.points_value,
                "channel_tag": payload.channel_tag.strip(),
            },
        )
        return CardBatchCreateResponse(
            ok=True,
            batch_id=batch_id,
            count=len(cards),
            points_value=payload.points_value,
            channel_tag=payload.channel_tag.strip(),
            codes=plaintext_codes,
            items=[CardItem.model_validate(c) for c in cards],
        )


@router.post("/cards/{card_id}/void", response_model=CardItem, operation_id="adminVoidCard")
def void_card(
    card_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CardItem:
    with atomic_write_tx(db):
        card = db.get(Card, card_id)
        if not card:
            raise AppError(404, "CARD_NOT_FOUND", "卡密不存在")
        if card.status != "unused":
            raise AppError(409, "CARD_NOT_UNUSED", "仅未使用的卡密可作废")

        res = db.execute(
            update(Card)
            .where(Card.id == card_id, Card.status == "unused")
            .values(status="void")
        )
        if res.rowcount != 1:
            raise AppError(409, "CARD_NOT_UNUSED", "仅未使用的卡密可作废")

        db.refresh(card)
        write_audit_log(
            db,
            admin,
            action="admin.card.void",
            target_type="card",
            target_id=card_id,
            before_obj={"status": "unused", "code_mask": card.code_mask},
            after_obj={"status": "void", "code_mask": card.code_mask},
        )
        return CardItem.model_validate(card)
