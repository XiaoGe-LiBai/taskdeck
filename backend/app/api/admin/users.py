"""Admin user management endpoints: list, reset password, adjust points, patch."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db
from app.core.errors import AppError
from app.core.security import hash_password
from app.deps import require_admin
from app.models import User
from app.schemas.admin import (
    AdminAdjustPointsRequest,
    AdminAdjustPointsResponse,
    AdminResetPasswordResponse,
    AdminUserItem,
    AdminUserListResponse,
    AdminUserUpdateRequest,
)
from app.services.ledger import adjust_points_atomic, write_audit_log
from app.services.vip import effective_level, effective_slots

router = APIRouter(tags=["admin-users"])


def _to_admin_user_item(user: User, db: Session) -> AdminUserItem:
    lvl = effective_level(user)
    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))
    return AdminUserItem(
        id=user.id,
        email=user.email,
        nickname=user.nickname,
        role=user.role,  # type: ignore[arg-type]
        status=user.status,  # type: ignore[arg-type]
        points_balance=int(user.points_balance or 0),
        points_spent=int(user.points_spent or 0),
        vip_level=lvl,
        vip_expire=user.vip_expire,
        slot_total=int(user.slot_total or 0),
        slot_used=slot_used,
        slot_effective=slot_eff,
        over_limit=slot_used > slot_eff,
        invite_code=user.invite_code,
        remark=user.remark,
        last_login_ip=user.last_login_ip,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.get("/users", response_model=AdminUserListResponse, operation_id="adminListUsers")
def list_users(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None),
    role: str | None = Query(default=None),
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> AdminUserListResponse:
    stmt = select(User)
    count_stmt = select(func.count(User.id))

    if q and q.strip():
        kw = f"%{q.strip().lower()}%"
        cond = or_(func.lower(User.email).like(kw), func.lower(User.nickname).like(kw))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if role:
        stmt = stmt.where(User.role == role)
        count_stmt = count_stmt.where(User.role == role)
    if status:
        stmt = stmt.where(User.status == status)
        count_stmt = count_stmt.where(User.status == status)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(desc(User.id)).offset((page - 1) * size).limit(size)
    ).all()

    return AdminUserListResponse(
        items=[_to_admin_user_item(u, db) for u in rows],
        total=total,
        page=page,
        size=size,
    )


@router.post(
    "/users/{user_id}/reset-password",
    response_model=AdminResetPasswordResponse,
    operation_id="adminResetUserPassword",
)
def reset_user_password(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminResetPasswordResponse:
    target = db.get(User, user_id)
    if not target:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")

    temp_password = f"Td!{secrets.token_urlsafe(10)}"
    # Compute Argon2id hash BEFORE entering SQLite BEGIN IMMEDIATE
    pw_hash = hash_password(temp_password)

    with atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        before = {"token_version": int(user.token_version or 1)}
        from datetime import timedelta
        from app.core.db import utc_iso, utc_now

        user.password_hash = pw_hash
        user.token_version = int(user.token_version or 1) + 1
        user.temp_password_expires_at = utc_iso(utc_now() + timedelta(hours=24))
        user.must_change_password = True
        db.flush()
        write_audit_log(
            db,
            admin,
            action="admin.user.reset_password",
            target_type="user",
            target_id=user.id,
            before_obj=before,
            after_obj={
                "token_version": user.token_version,
                "temp_password_expires_at": user.temp_password_expires_at,
                "must_change_password": True,
            },
        )

    return AdminResetPasswordResponse(
        ok=True,
        user_id=user_id,
        temporary_password=temp_password,
        message="已重置临时密码（24 小时内有效，首次登录后请及时改密）并吊销全部旧会话",
    )


@router.post(
    "/users/{user_id}/adjust-points",
    response_model=AdminAdjustPointsResponse,
    operation_id="adminAdjustUserPoints",
)
def adjust_user_points(
    user_id: int,
    payload: AdminAdjustPointsRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminAdjustPointsResponse:
    clean_note = payload.note.strip()
    if abs(int(payload.delta)) >= 10000 and len(clean_note) < 2:
        raise AppError(
            400,
            "LARGE_ADJUST_NOTE_REQUIRED",
            "大额积分调整（>= 100.00 PTS）必须填写至少 2 个字的备注说明",
        )

    with atomic_write_tx(db):
        from app.api.notifications import push_notification

        user = db.get(User, user_id)
        if not user:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        before_balance = int(user.points_balance or 0)
        tx = adjust_points_atomic(
            db,
            user_id,
            payload.delta,
            operator=admin,
            note=clean_note,
        )
        sign = "+" if payload.delta >= 0 else ""
        push_notification(
            db,
            user_id,
            kind="points",
            title="积分账户变动",
            body=f"管理员调整积分 {sign}{payload.delta / 100:.2f} PTS（余额 {tx.balance_after / 100:.2f} PTS）"
            + (f"：{clean_note}" if clean_note else ""),
            ref_id=f"tx:{tx.id}",
        )
        write_audit_log(
            db,
            admin,
            action="admin.user.adjust_points",
            target_type="user",
            target_id=user_id,
            before_obj={"points_balance": before_balance},
            after_obj={
                "points_balance": tx.balance_after,
                "delta": payload.delta,
                "note": payload.note.strip(),
                "transaction_id": tx.id,
            },
        )
        return AdminAdjustPointsResponse(
            ok=True,
            user_id=user_id,
            delta=payload.delta,
            balance_after=tx.balance_after,
            transaction_id=tx.id,
        )


@router.patch("/users/{user_id}", response_model=AdminUserItem, operation_id="adminUpdateUser")
def update_user(
    user_id: int,
    payload: AdminUserUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserItem:
    with atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")

        if user.id == admin.id:
            if payload.status == "banned":
                raise AppError(400, "CANNOT_BAN_SELF", "不能停用当前管理员自身账号")
            if payload.role == "user":
                raise AppError(400, "CANNOT_DEMOTE_SELF", "不能降级当前管理员自身权限")

        before = {
            "nickname": user.nickname,
            "status": user.status,
            "role": user.role,
            "vip_level": user.vip_level,
            "vip_expire": user.vip_expire,
            "slot_total": user.slot_total,
            "remark": user.remark,
            "token_version": user.token_version,
        }

        revoke_sessions = False
        if payload.nickname is not None:
            user.nickname = payload.nickname.strip()
        if payload.status is not None and payload.status != user.status:
            user.status = payload.status
            if payload.status == "banned":
                revoke_sessions = True
        if payload.role is not None and payload.role != user.role:
            user.role = payload.role
            revoke_sessions = True
        if payload.vip_level is not None:
            user.vip_level = payload.vip_level
        if "vip_expire" in payload.model_fields_set:
            user.vip_expire = (payload.vip_expire or "").strip() or None
        if payload.slot_total is not None:
            user.slot_total = payload.slot_total
        if payload.remark is not None:
            user.remark = payload.remark
        if revoke_sessions:
            user.token_version = int(user.token_version or 1) + 1

        db.flush()
        after = {
            "nickname": user.nickname,
            "status": user.status,
            "role": user.role,
            "vip_level": user.vip_level,
            "vip_expire": user.vip_expire,
            "slot_total": user.slot_total,
            "remark": user.remark,
            "token_version": user.token_version,
        }
        write_audit_log(
            db,
            admin,
            action="admin.user.update",
            target_type="user",
            target_id=user.id,
            before_obj=before,
            after_obj=after,
        )
        return _to_admin_user_item(user, db)
