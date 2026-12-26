"""User bound accounts and hosting slot management endpoints."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db
from app.core.errors import AppError
from app.deps import get_current_user
from app.models import ServiceEndpoint, User, UserBoundAccount
from app.schemas.common import ActionMessageResponse
from app.schemas.me import BoundAccountOut, MyAccountsResponse
from app.services.ledger import release_slot_atomic
from app.services.vip import effective_slots

router = APIRouter(prefix="/me", tags=["me"])


def _safe_meta(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


@router.get("/accounts", response_model=MyAccountsResponse, operation_id="listMyAccounts")
def list_my_accounts(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MyAccountsResponse:
    rows = db.scalars(
        select(UserBoundAccount)
        .where(UserBoundAccount.user_id == user.id)
        .order_by(UserBoundAccount.id.desc())
    ).all()
    ep_ids = {r.endpoint_id for r in rows}
    ep_names: dict[int, str] = {}
    if ep_ids:
        for ep in db.scalars(select(ServiceEndpoint).where(ServiceEndpoint.id.in_(ep_ids))).all():
            ep_names[ep.id] = ep.name

    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))
    slot_total = int(user.slot_total or 0)
    over_limit = slot_used > slot_eff

    return MyAccountsResponse(
        items=[
            BoundAccountOut(
                id=r.id,
                user_id=r.user_id,
                endpoint_id=r.endpoint_id,
                endpoint_name=ep_names.get(r.endpoint_id, ""),
                channel=r.channel,  # type: ignore[arg-type]
                external_ref=r.external_ref,
                nickname=r.nickname,
                status=r.status,  # type: ignore[arg-type]
                meta=_safe_meta(r.meta_json),
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rows
        ],
        slot_used=slot_used,
        slot_total=slot_total,
        slot_effective=slot_eff,
        over_limit=over_limit,
        can_bind_more=slot_used < slot_eff,
    )


@router.delete(
    "/accounts/{account_id}",
    response_model=ActionMessageResponse,
    operation_id="unbindMyAccount",
)
def unbind_my_account(
    account_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        res = db.execute(
            delete(UserBoundAccount).where(
                UserBoundAccount.id == account_id,
                UserBoundAccount.user_id == user.id,
            )
        )
        if res.rowcount != 1:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权解绑")
        release_slot_atomic(db, user.id)

    return ActionMessageResponse(ok=True, message="已解绑托管账号并释放 1 个车位")
