"""Email/password authentication, invite/whitelist registration, refresh & session revocation."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import atomic_write_tx, get_db, run_in_db, utc_iso, utc_now
from app.core.errors import AppError
from app.core.ratelimit import extract_client_ip, login_rate_limiter
from app.core.security import (
    clear_auth_cookies,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password_async,
    set_auth_cookies,
    verify_password_async,
)
from app.deps import _validate_active_user, get_current_user, to_user_profile
from app.models import EmailWhitelist, InviteCode, User
from app.schemas.auth import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserProfile,
)
from app.schemas.common import ActionMessageResponse
from app.services.ledger import consume_invite_code_atomic, consume_whitelist_atomic
from app.services.vip import parse_utc_iso

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse, operation_id="authLogin")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> TokenResponse:
    ip = extract_client_ip(request)
    email = payload.email
    login_rate_limiter.ensure_allowed(ip, email)

    def _load_snapshot(db: Session) -> tuple[int, str, str] | None:
        user = db.scalar(select(User).where(User.email == email))
        if not user:
            return None
        return int(user.id), str(user.password_hash), str(user.status)

    snapshot = await run_in_db(_load_snapshot)
    if snapshot is None or not await verify_password_async(payload.password, snapshot[1]):
        login_rate_limiter.record_failure(ip, email)
        raise AppError(401, "AUTH_INVALID_CREDENTIALS", "邮箱或密码不正确")

    user_id, _, status = snapshot
    if status != "normal":
        raise AppError(403, "AUTH_USER_DISABLED", "账号已被停用")

    login_rate_limiter.reset(ip, email)

    def _record_login(db: Session) -> tuple[UserProfile, str, int]:
        with atomic_write_tx(db):
            user = db.get(User, user_id)
            if not user:
                raise AppError(401, "AUTH_USER_NOT_FOUND", "账号不存在")
            if user.status != "normal":
                raise AppError(403, "AUTH_USER_DISABLED", "账号已被停用")
            user.last_login_ip = ip
            user.last_login_at = utc_iso()
            db.flush()
            return (
                to_user_profile(user, db),
                user.role,
                int(user.token_version or 1),
            )

    profile, role, token_version = await run_in_db(_record_login)
    access_token, expires_in = create_access_token(profile.id, role, token_version)
    refresh_token, _ = create_refresh_token(profile.id, role, token_version)
    set_auth_cookies(response, access_token, refresh_token)
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=profile,
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=201,
    operation_id="authRegister",
)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
) -> TokenResponse:
    email = payload.email
    invite_raw = (payload.invite_code or "").strip().upper()
    ip = extract_client_ip(request)

    def _precheck_admission(db: Session) -> None:
        if db.scalar(select(User.id).where(User.email == email)) is not None:
            raise AppError(409, "AUTH_EMAIL_EXISTS", "该邮箱已注册")
        if invite_raw:
            invite = db.scalar(select(InviteCode).where(InviteCode.code == invite_raw))
            if not invite:
                raise AppError(403, "AUTH_INVITE_INVALID", "邀请码无效")
            if invite.status != "active":
                raise AppError(403, "AUTH_INVITE_DISABLED", "邀请码已停用或已耗尽")
            if invite.expires_at:
                exp = parse_utc_iso(invite.expires_at)
                if exp is not None and exp <= utc_now():
                    raise AppError(403, "AUTH_INVITE_EXPIRED", "邀请码已过期")
            if invite.max_uses > 0 and invite.used_count >= invite.max_uses:
                raise AppError(409, "AUTH_INVITE_EXHAUSTED", "邀请码已达到使用上限")
        else:
            wl = db.scalar(select(EmailWhitelist).where(EmailWhitelist.email == email))
            if not wl:
                raise AppError(
                    403,
                    "AUTH_ADMISSION_REQUIRED",
                    "当前邮箱未在白名单内，请提供有效邀请码",
                )
            if wl.used:
                raise AppError(409, "WHITELIST_ALREADY_USED", "该白名单邮箱已被注册")

    await run_in_db(_precheck_admission)

    pw_hash = await hash_password_async(payload.password)
    clean_nick = payload.nickname.strip()[:60] or email.split("@", 1)[0]

    def _commit_register(db: Session) -> tuple[UserProfile, str, int]:
        with atomic_write_tx(db):
            if db.scalar(select(User.id).where(User.email == email)) is not None:
                raise AppError(409, "AUTH_EMAIL_EXISTS", "该邮箱已注册")

            inviter_id: int | None = None
            if invite_raw:
                invite = consume_invite_code_atomic(db, invite_raw)
                inviter_id = invite.created_by
            else:
                wl = consume_whitelist_atomic(db, email)
                inviter_id = wl.created_by

            now_ts = utc_iso()
            user = User(
                email=email,
                password_hash=pw_hash,
                nickname=clean_nick,
                role="user",
                status="normal",
                points_balance=0,
                points_spent=0,
                slot_total=0,
                slot_used=0,
                invite_code=f"TD{secrets.token_hex(3).upper()}",
                inviter_id=inviter_id,
                token_version=1,
                last_login_ip=ip,
                last_login_at=now_ts,
                created_at=now_ts,
            )
            db.add(user)
            try:
                db.flush()
            except IntegrityError as exc:
                raise AppError(409, "AUTH_EMAIL_EXISTS", "该邮箱已注册") from exc
            return (
                to_user_profile(user, db),
                user.role,
                int(user.token_version or 1),
            )

    profile, role, token_version = await run_in_db(_commit_register)
    access_token, expires_in = create_access_token(profile.id, role, token_version)
    refresh_token, _ = create_refresh_token(profile.id, role, token_version)
    set_auth_cookies(response, access_token, refresh_token)
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=profile,
    )


@router.post("/refresh", response_model=TokenResponse, operation_id="authRefresh")
def refresh_tokens(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
    db: Session = Depends(get_db),
) -> TokenResponse:
    settings = get_settings()
    token = request.cookies.get(settings.refresh_cookie_name)
    if not token and payload and payload.refresh_token:
        token = payload.refresh_token.strip()
    if not token:
        raise AppError(401, "AUTH_REFRESH_REQUIRED", "缺少刷新令牌，请重新登录")

    claims = decode_refresh_token(token)
    if not claims or "user_id" not in claims:
        raise AppError(401, "AUTH_REFRESH_INVALID", "刷新令牌无效或已过期")

    try:
        user_id = int(claims["user_id"])
        token_version = int(claims.get("token_version", 1))
    except (ValueError, TypeError) as exc:
        raise AppError(401, "AUTH_REFRESH_INVALID", "刷新令牌无效或已过期") from exc

    # Validates token_version WITHOUT incrementing it (multi-tab safe)
    user = _validate_active_user(db, user_id, token_version)
    ver = int(user.token_version or 1)
    access_token, expires_in = create_access_token(user.id, user.role, ver)
    new_refresh, _ = create_refresh_token(user.id, user.role, ver)
    set_auth_cookies(response, access_token, new_refresh)
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=to_user_profile(user, db),
    )


@router.post("/logout", response_model=ActionMessageResponse, operation_id="authLogout")
def logout(response: Response) -> ActionMessageResponse:
    clear_auth_cookies(response)
    return ActionMessageResponse(ok=True, message="已退出当前登录")


@router.post("/logout-all", response_model=ActionMessageResponse, operation_id="authLogoutAll")
def logout_all(
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        db.execute(
            update(User)
            .where(User.id == user.id)
            .values(token_version=User.token_version + 1)
        )
    clear_auth_cookies(response)
    return ActionMessageResponse(ok=True, message="已注销全部设备会话")


@router.get("/me", response_model=UserProfile, operation_id="authMe")
def me(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    return to_user_profile(user, db)
