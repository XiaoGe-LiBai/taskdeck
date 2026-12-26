"""Admin invite code & email whitelist management endpoints."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import EmailWhitelist, InviteCode, User
from app.schemas.admin import (
    InviteCodeCreateRequest,
    InviteCodeItem,
    InviteCodeListResponse,
    WhitelistCreateRequest,
    WhitelistItem,
    WhitelistListResponse,
)
from app.schemas.common import ActionMessageResponse
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-access"])


@router.get("/invites", response_model=InviteCodeListResponse, operation_id="adminListInvites")
def list_invites(db: Session = Depends(get_db)) -> InviteCodeListResponse:
    rows = db.scalars(select(InviteCode).order_by(desc(InviteCode.id))).all()
    return InviteCodeListResponse(
        items=[InviteCodeItem.model_validate(r) for r in rows],
        total=len(rows),
    )


@router.post(
    "/invites",
    response_model=InviteCodeItem,
    status_code=201,
    operation_id="adminCreateInvite",
)
def create_invite(
    payload: InviteCodeCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> InviteCodeItem:
    raw_code = (payload.code or "").strip().upper()
    code = raw_code or f"INV-{secrets.token_hex(4).upper()}"
    if payload.kind == "single":
        max_uses = 1
    elif payload.kind == "permanent":
        max_uses = 0
    else:
        max_uses = max(1, int(payload.max_uses))

    with atomic_write_tx(db):
        if db.scalar(select(InviteCode.id).where(InviteCode.code == code)) is not None:
            raise AppError(409, "INVITE_CODE_EXISTS", "邀请码已存在")

        row = InviteCode(
            code=code,
            kind=payload.kind,
            max_uses=max_uses,
            used_count=0,
            expires_at=(payload.expires_at or "").strip() or None,
            status="active",
            note=payload.note.strip(),
            created_by=admin.id,
            created_at=utc_iso(),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(409, "INVITE_CODE_EXISTS", "邀请码已存在") from exc

        write_audit_log(
            db,
            admin,
            action="admin.invite.create",
            target_type="invite_code",
            target_id=row.id,
            before_obj={},
            after_obj={"code": row.code, "kind": row.kind, "max_uses": row.max_uses},
        )
        return InviteCodeItem.model_validate(row)


@router.delete(
    "/invites/{invite_id}",
    response_model=ActionMessageResponse,
    operation_id="adminDeleteInvite",
)
def delete_invite(
    invite_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        row = db.get(InviteCode, invite_id)
        if not row:
            raise AppError(404, "INVITE_NOT_FOUND", "邀请码不存在")
        before = {"code": row.code, "kind": row.kind, "used_count": row.used_count}
        db.delete(row)
        db.flush()
        write_audit_log(
            db,
            admin,
            action="admin.invite.delete",
            target_type="invite_code",
            target_id=invite_id,
            before_obj=before,
            after_obj={},
        )
    return ActionMessageResponse(ok=True, message="邀请码已删除")


@router.get("/whitelist", response_model=WhitelistListResponse, operation_id="adminListWhitelist")
def list_whitelist(db: Session = Depends(get_db)) -> WhitelistListResponse:
    rows = db.scalars(select(EmailWhitelist).order_by(desc(EmailWhitelist.id))).all()
    return WhitelistListResponse(
        items=[WhitelistItem.model_validate(r) for r in rows],
        total=len(rows),
    )


@router.post(
    "/whitelist",
    response_model=WhitelistItem,
    status_code=201,
    operation_id="adminCreateWhitelist",
)
def create_whitelist(
    payload: WhitelistCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> WhitelistItem:
    email = payload.email
    with atomic_write_tx(db):
        if db.scalar(select(EmailWhitelist.id).where(EmailWhitelist.email == email)) is not None:
            raise AppError(409, "WHITELIST_EXISTS", "该邮箱已在白名单中")

        row = EmailWhitelist(
            email=email,
            used=False,
            note=payload.note.strip(),
            created_by=admin.id,
            created_at=utc_iso(),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(409, "WHITELIST_EXISTS", "该邮箱已在白名单中") from exc

        write_audit_log(
            db,
            admin,
            action="admin.whitelist.create",
            target_type="email_whitelist",
            target_id=row.id,
            before_obj={},
            after_obj={"email": row.email, "note": row.note},
        )
        return WhitelistItem.model_validate(row)


@router.delete(
    "/whitelist/{entry_id}",
    response_model=ActionMessageResponse,
    operation_id="adminDeleteWhitelist",
)
def delete_whitelist(
    entry_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        row = db.get(EmailWhitelist, entry_id)
        if not row:
            raise AppError(404, "WHITELIST_NOT_FOUND", "白名单记录不存在")
        before = {"email": row.email, "used": row.used}
        db.delete(row)
        db.flush()
        write_audit_log(
            db,
            admin,
            action="admin.whitelist.delete",
            target_type="email_whitelist",
            target_id=entry_id,
            before_obj=before,
            after_obj={},
        )
    return ActionMessageResponse(ok=True, message="白名单记录已删除")
