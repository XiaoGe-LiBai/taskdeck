"""FastAPI dependency helpers for auth, SSE auth, RBAC, and user profile projection."""
from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db, run_in_db
from app.core.errors import AppError
from app.core.security import decode_token, sse_ticket_manager
from app.models import User
from app.schemas.auth import UserProfile
from app.services.vip import effective_level, effective_slots, vip_meta


def to_user_profile(user: User, db: Session | None = None) -> UserProfile:
    lvl = effective_level(user)
    meta = vip_meta(lvl, db=db)
    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))
    return UserProfile(
        id=user.id,
        email=user.email,
        nickname=user.nickname or user.email.split("@", 1)[0],
        role=user.role,  # type: ignore[arg-type]
        status=user.status,  # type: ignore[arg-type]
        points_balance=int(user.points_balance or 0),
        points_spent=int(user.points_spent or 0),
        slot_total=int(user.slot_total or 0),
        slot_used=slot_used,
        slot_effective=slot_eff,
        over_limit=slot_used > slot_eff,
        vip_level=lvl,
        vip_level_name=str(meta["name"]),
        vip_code=str(meta["code"]),
        vip_expire=user.vip_expire,
        signin_mult=float(meta["signin_mult"]),
        pay_bps=int(meta["pay_bps"]),
        invite_code=user.invite_code,
        member_no=f"TD-{user.id:05d}",
        last_login_at=user.last_login_at,
        must_change_password=bool(getattr(user, "must_change_password", False)),
        created_at=user.created_at,
    )


def _extract_access_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(get_settings().access_cookie_name)
    if cookie_token:
        return cookie_token
    return None


def _validate_active_user(db: Session, user_id: int, token_version: int) -> User:
    user = db.get(User, user_id)
    if not user:
        raise AppError(401, "AUTH_USER_NOT_FOUND", "账号不存在")
    if user.status != "normal":
        raise AppError(403, "AUTH_USER_DISABLED", "账号已被停用")
    if int(token_version) != int(user.token_version or 1):
        raise AppError(401, "AUTH_SESSION_REVOKED", "会话已失效，请重新登录")
    return user


def _decode_access_claims(request: Request) -> tuple[int, int]:
    token = _extract_access_token(request)
    if not token:
        raise AppError(401, "AUTH_REQUIRED", "请先登录")
    payload = decode_token(token, expected_type="access")
    if not payload or "user_id" not in payload:
        raise AppError(401, "AUTH_TOKEN_INVALID", "登录已过期，请重新登录")
    try:
        user_id = int(payload["user_id"])
        token_version = int(payload.get("token_version", 1))
    except (ValueError, TypeError) as exc:
        raise AppError(401, "AUTH_TOKEN_INVALID", "登录已过期，请重新登录") from exc
    return user_id, token_version


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id, token_version = _decode_access_claims(request)
    return _validate_active_user(db, user_id, token_version)


async def get_current_user_async(request: Request) -> User:
    """Authenticate request via short-lived DB session so no QueuePool connection is held across async awaits."""
    user_id, token_version = _decode_access_claims(request)

    def _load(db: Session) -> User:
        user = _validate_active_user(db, user_id, token_version)
        db.expunge(user)
        return user

    return await run_in_db(_load)


async def get_current_user_sse(request: Request) -> User:
    ticket = request.query_params.get("ticket")
    if ticket is not None:
        data = sse_ticket_manager.consume(ticket.strip())
        if data is None:
            raise AppError(401, "SSE_TICKET_INVALID", "SSE 票据无效或已过期")
        user_id, token_version = data.user_id, data.token_version

        def _load_ticket_user(db: Session) -> User:
            user = _validate_active_user(db, user_id, token_version)
            db.expunge(user)
            return user

        return await run_in_db(_load_ticket_user)
    return await get_current_user_async(request)


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise AppError(403, "FORBIDDEN_ADMIN_ONLY", "需要管理员权限")
    return user


async def require_admin_async(
    user: User = Depends(get_current_user_async),
) -> User:
    if user.role != "admin":
        raise AppError(403, "FORBIDDEN_ADMIN_ONLY", "需要管理员权限")
    return user
