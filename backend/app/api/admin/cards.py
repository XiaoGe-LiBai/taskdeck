"""Admin card management: list (with server mask search & archive filter), batch summary, bulk ops, HMAC batch create, void."""
from __future__ import annotations

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, delete, desc, func, select, update
from sqlalchemy.orm import Session

from app.core.crypto import hash_card_code, mask_card_code
from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import Card, PointsTransaction, User
from app.schemas.admin import (
    CardBatchCreateRequest,
    CardBatchCreateResponse,
    CardBatchSummaryItem,
    CardBatchSummaryResponse,
    CardBulkActionRequest,
    CardBulkActionResponse,
    CardItem,
    CardListResponse,
)
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-cards"])


def _enrich_card_items(db: Session, rows: list[Card]) -> list[CardItem]:
    if not rows:
        return []
    user_ids = {int(r.user_id) for r in rows if r.user_id is not None} | {
        int(r.created_by) for r in rows if r.created_by is not None
    }
    user_map: dict[int, User] = {}
    if user_ids:
        for u in db.scalars(select(User).where(User.id.in_(user_ids))).all():
            user_map[u.id] = u

    card_refs = [f"card:{r.id}" for r in rows if r.status == "used"]
    balance_map: dict[str, int] = {}
    if card_refs:
        for tx in db.scalars(
            select(PointsTransaction).where(
                PointsTransaction.tx_type == "redeem",
                PointsTransaction.ref_id.in_(card_refs),
            )
        ).all():
            if tx.ref_id:
                balance_map[tx.ref_id] = int(tx.balance_after or 0)

    items: list[CardItem] = []
    for r in rows:
        used_user = user_map.get(r.user_id) if r.user_id is not None else None
        creator = user_map.get(r.created_by) if r.created_by is not None else None
        items.append(
            CardItem(
                id=r.id,
                code_mask=r.code_mask,
                points_value=int(r.points_value),
                channel_tag=r.channel_tag or "default",
                batch_id=r.batch_id,
                status=r.status,  # type: ignore[arg-type]
                user_id=r.user_id,
                used_at=r.used_at,
                used_user_email=used_user.email if used_user else "",
                used_user_nickname=used_user.nickname if used_user else "",
                used_balance_after=balance_map.get(f"card:{r.id}"),
                created_by=r.created_by,
                creator_label=(creator.nickname or creator.email) if creator else "",
                archived_at=r.archived_at,
                created_at=r.created_at,
            )
        )
    return items


@router.get("/cards", response_model=CardListResponse, operation_id="adminListCards")
def list_cards(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
    batch_id: str | None = Query(default=None),
    channel_tag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    archived: Literal["active", "archived", "all"] = Query(default="active"),
    db: Session = Depends(get_db),
) -> CardListResponse:
    stmt = select(Card)
    count_stmt = select(func.count(Card.id))

    if archived == "active":
        stmt = stmt.where(Card.archived_at.is_(None))
        count_stmt = count_stmt.where(Card.archived_at.is_(None))
    elif archived == "archived":
        stmt = stmt.where(Card.archived_at.is_not(None))
        count_stmt = count_stmt.where(Card.archived_at.is_not(None))

    if status:
        stmt = stmt.where(Card.status == status)
        count_stmt = count_stmt.where(Card.status == status)
    if batch_id:
        stmt = stmt.where(Card.batch_id == batch_id.strip())
        count_stmt = count_stmt.where(Card.batch_id == batch_id.strip())
    if channel_tag:
        stmt = stmt.where(Card.channel_tag == channel_tag.strip())
        count_stmt = count_stmt.where(Card.channel_tag == channel_tag.strip())
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(Card.code_mask.ilike(needle))
        count_stmt = count_stmt.where(Card.code_mask.ilike(needle))

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(desc(Card.id)).offset((page - 1) * size).limit(size)
        ).all()
    )
    return CardListResponse(
        items=_enrich_card_items(db, rows),
        total=total,
        page=page,
        size=size,
    )


@router.get(
    "/cards/batches",
    response_model=CardBatchSummaryResponse,
    operation_id="adminListCardBatches",
)
def list_card_batches(
    channel_tag: str | None = Query(default=None),
    archived: Literal["active", "archived", "all"] = Query(default="active"),
    db: Session = Depends(get_db),
) -> CardBatchSummaryResponse:
    stmt = select(
        Card.batch_id,
        func.max(Card.points_value).label("points_value"),
        func.max(Card.channel_tag).label("channel_tag"),
        func.count(Card.id).label("total_count"),
        func.sum(case((Card.status == "unused", 1), else_=0)).label("unused_count"),
        func.sum(case((Card.status == "used", 1), else_=0)).label("used_count"),
        func.sum(case((Card.status == "void", 1), else_=0)).label("void_count"),
        func.sum(case((Card.archived_at.is_not(None), 1), else_=0)).label("archived_count"),
        func.max(Card.created_by).label("created_by"),
        func.min(Card.created_at).label("created_at"),
    )
    if archived == "active":
        stmt = stmt.where(Card.archived_at.is_(None))
    elif archived == "archived":
        stmt = stmt.where(Card.archived_at.is_not(None))
    if channel_tag and channel_tag.strip():
        stmt = stmt.where(Card.channel_tag == channel_tag.strip())

    stmt = stmt.group_by(Card.batch_id).order_by(desc(func.max(Card.id)))
    raw_rows = db.execute(stmt).all()

    creator_ids = {int(r.created_by) for r in raw_rows if r.created_by is not None}
    creator_map: dict[int, str] = {}
    if creator_ids:
        for u in db.scalars(select(User).where(User.id.in_(creator_ids))).all():
            creator_map[u.id] = u.nickname or u.email

    items = [
        CardBatchSummaryItem(
            batch_id=str(r.batch_id),
            points_value=int(r.points_value or 0),
            channel_tag=str(r.channel_tag or "default"),
            total_count=int(r.total_count or 0),
            unused_count=int(r.unused_count or 0),
            used_count=int(r.used_count or 0),
            void_count=int(r.void_count or 0),
            archived_count=int(r.archived_count or 0),
            creator_label=creator_map.get(int(r.created_by), "") if r.created_by is not None else "",
            created_at=str(r.created_at or ""),
        )
        for r in raw_rows
    ]
    return CardBatchSummaryResponse(items=items, total=len(items))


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
    clean_prefix = "".join(ch for ch in payload.prefix.strip().upper() if ch.isalnum()) or "XG"
    clean_channel = payload.channel_tag.strip() or "default"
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
                    channel_tag=clean_channel,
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
                "channel_tag": clean_channel,
            },
        )
        return CardBatchCreateResponse(
            ok=True,
            batch_id=batch_id,
            count=len(cards),
            points_value=payload.points_value,
            channel_tag=clean_channel,
            creator_label=admin.nickname or admin.email,
            created_at=now_ts,
            codes=plaintext_codes,
            items=_enrich_card_items(db, cards),
        )


@router.post(
    "/cards/bulk",
    response_model=CardBulkActionResponse,
    operation_id="adminBulkCards",
)
def bulk_cards(
    payload: CardBulkActionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CardBulkActionResponse:
    if not payload.card_ids and not (payload.batch_id and payload.batch_id.strip()):
        raise AppError(400, "EMPTY_SELECTION", "请指定要操作的卡密 ID 列表或批次 ID")

    with atomic_write_tx(db):
        stmt = select(Card)
        if payload.card_ids:
            stmt = stmt.where(Card.id.in_(payload.card_ids))
        elif payload.batch_id:
            stmt = stmt.where(Card.batch_id == payload.batch_id.strip())
        targets = list(db.scalars(stmt).all())
        if not targets:
            return CardBulkActionResponse(ok=True, affected=0, skipped=0, message="未匹配到任何卡密")

        ids = [c.id for c in targets]
        now_ts = utc_iso()
        affected = 0
        skipped = 0

        if payload.action == "void":
            res = db.execute(
                update(Card)
                .where(Card.id.in_(ids), Card.status == "unused")
                .values(status="void")
            )
            affected = int(res.rowcount or 0)
            skipped = len(ids) - affected
            msg = f"批量作废完成：成功 {affected} 张" + (f"，跳过非未使用 {skipped} 张" if skipped else "")
        elif payload.action == "archive":
            res = db.execute(
                update(Card)
                .where(Card.id.in_(ids), Card.archived_at.is_(None))
                .values(archived_at=now_ts)
            )
            affected = int(res.rowcount or 0)
            skipped = len(ids) - affected
            msg = f"批量归档完成：已归档 {affected} 张"
        elif payload.action == "unarchive":
            res = db.execute(
                update(Card)
                .where(Card.id.in_(ids), Card.archived_at.is_not(None))
                .values(archived_at=None)
            )
            affected = int(res.rowcount or 0)
            skipped = len(ids) - affected
            msg = f"取消归档完成：已恢复 {affected} 张"
        else:
            # Physically delete ONLY unused or void cards; used cards are strictly protected.
            deletable_ids = [c.id for c in targets if c.status in ("unused", "void")]
            skipped = len(ids) - len(deletable_ids)
            if deletable_ids:
                res = db.execute(delete(Card).where(Card.id.in_(deletable_ids)))
                affected = int(res.rowcount or 0)
            msg = f"批量删除完成：已删除 {affected} 张" + (
                f"，已跳过已兑换卡密 {skipped} 张（禁止物理删除）" if skipped else ""
            )

        write_audit_log(
            db,
            admin,
            action=f"admin.card.bulk_{payload.action}",
            target_type="card_batch" if payload.batch_id else "cards",
            target_id=payload.batch_id or f"{len(ids)}_cards",
            before_obj={"count": len(ids)},
            after_obj={"action": payload.action, "affected": affected, "skipped": skipped},
        )
        return CardBulkActionResponse(ok=True, affected=affected, skipped=skipped, message=msg)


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
        return _enrich_card_items(db, [card])[0]
