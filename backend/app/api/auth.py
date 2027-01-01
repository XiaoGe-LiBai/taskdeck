"""Email/password authentication, invite/whitelist registration, refresh & session revocation."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import atomic_write_tx, get_db, run_in_db, utc_iso, utc_now
from app.core.errors import AppError
from app.core.ratelimit import extract_client_ip, login_rate_limiter, otp_rate_limiter
from app.core.security import (
    clear_auth_cookies,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password_async,
    set_auth_cookies,
    verify_password_async,
)
from pydantic import BaseModel, Field

from app.deps import _validate_active_user, get_current_user, get_current_user_async, to_user_profile
from app.models import EmailVerificationCode, EmailWhitelist, InviteCode, User
from app.schemas.auth import (
    LoginRequest,
    PublicAuthConfigResponse,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SendEmailOtpRequest,
    SendEmailOtpResponse,
    TokenResponse,
    UserProfile,
)
from app.schemas.common import ActionMessageResponse
from app.services.email_otp import (
    OTP_MAX_ATTEMPTS,
    OTP_TTL_SECONDS,
    EffectiveSmtpConfig,
    generate_otp_code,
    get_admission_policy,
    get_public_auth_config,
    get_register_bonus_config,
    hash_otp_code,
    load_effective_smtp_config,
    otp_expiry_iso,
    send_otp_email_sync,
    validate_email_domain_policy,
    verify_and_consume_otp_atomic,
)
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
            if user.temp_password_expires_at:
                temp_exp = parse_utc_iso(user.temp_password_expires_at)
                if temp_exp is not None and temp_exp <= utc_now():
                    raise AppError(
                        403,
                        "TEMP_PASSWORD_EXPIRED",
                        "临时密码已过期，请使用邮箱找回密码或联系管理员重新重置",
                    )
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


def _precheck_invite_or_admission(
    db: Session,
    email: str,
    invite_raw: str,
) -> tuple[bool, bool]:
    """Return (has_valid_invite, has_unused_whitelist). Never consumes anything."""
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise AppError(409, "AUTH_EMAIL_EXISTS", "该邮箱已注册")

    validate_email_domain_policy(db, email)
    policy = get_admission_policy(db)
    invite_required = bool(policy["invite_code_required"])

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
        return True, False

    wl = db.scalar(select(EmailWhitelist).where(EmailWhitelist.email == email))
    has_unused_wl = bool(wl and not wl.used)
    if invite_required and not has_unused_wl:
        if wl and wl.used:
            raise AppError(409, "WHITELIST_ALREADY_USED", "该白名单邮箱已被注册")
        raise AppError(
            403,
            "AUTH_ADMISSION_REQUIRED",
            "当前站点开启了邀请码准入，请填写有效邀请码",
        )
    return False, has_unused_wl


@router.get(
    "/public-config",
    response_model=PublicAuthConfigResponse,
    operation_id="authPublicConfig",
)
def public_config(db: Session = Depends(get_db)) -> PublicAuthConfigResponse:
    return PublicAuthConfigResponse(**get_public_auth_config(db))


@router.post(
    "/send-email-code",
    response_model=SendEmailOtpResponse,
    operation_id="authSendEmailCode",
)
async def send_email_code(
    payload: SendEmailOtpRequest,
    request: Request,
) -> SendEmailOtpResponse:
    email = payload.email
    invite_raw = (payload.invite_code or "").strip().upper()
    ip = extract_client_ip(request)
    settings = get_settings()

    def _precheck(db: Session) -> tuple[str, bool, EffectiveSmtpConfig]:
        cfg = get_public_auth_config(db)
        smtp_cfg = load_effective_smtp_config(db)
        sname = str(cfg["site_name"] or settings.app_name)
        if payload.purpose == "reset_password":
            # Anti-enumeration: never reveal whether the email exists
            u = db.scalar(select(User).where(User.email == email, User.status == "normal"))
            return sname, (u is not None), smtp_cfg
        _precheck_invite_or_admission(db, email, invite_raw)
        return sname, True, smtp_cfg

    site_name, should_deliver, smtp_cfg = await run_in_db(_precheck)

    if not smtp_cfg.is_configured and not (settings.debug or settings.dev_otp_expose):
        raise AppError(
            503,
            "SMTP_NOT_CONFIGURED",
            "邮件服务未配置，暂无法发送验证码，请联系管理员",
        )

    otp_rate_limiter.ensure_and_record(ip, email)
    if not should_deliver:
        # Return identical neutral response to prevent email enumeration
        return SendEmailOtpResponse(
            ok=True,
            message="若该邮箱已注册，验证码已发送至邮箱，5 分钟内有效",
            cooldown_seconds=60,
            expires_in_seconds=OTP_TTL_SECONDS,
            delivery_mode="smtp" if smtp_cfg.is_configured else "dev_fallback",
            dev_code=None,
        )

    code = generate_otp_code()
    code_hash = hash_otp_code(email, code, purpose=payload.purpose)
    expires_at = otp_expiry_iso(OTP_TTL_SECONDS)

    if smtp_cfg.is_configured:
        await run_in_threadpool(
            send_otp_email_sync,
            email,
            code,
            smtp_cfg=smtp_cfg,
            site_name=site_name,
            ttl_minutes=OTP_TTL_SECONDS // 60,
            purpose=payload.purpose,
        )

    def _store_otp(db: Session) -> None:
        with atomic_write_tx(db):
            db.add(
                EmailVerificationCode(
                    email=email,
                    purpose=payload.purpose,
                    code_hash=code_hash,
                    expires_at=expires_at,
                    used_at=None,
                    attempts=0,
                    created_ip=ip,
                    created_at=utc_iso(),
                )
            )

    await run_in_db(_store_otp)

    if smtp_cfg.is_configured:
        return SendEmailOtpResponse(
            ok=True,
            message="验证码已发送至邮箱，5 分钟内有效",
            cooldown_seconds=60,
            expires_in_seconds=OTP_TTL_SECONDS,
            delivery_mode="smtp",
            dev_code=None,
        )

    return SendEmailOtpResponse(
        ok=True,
        message="当前为开发降级模式（未配置 SMTP），请使用返回的测试验证码",
        cooldown_seconds=60,
        expires_in_seconds=OTP_TTL_SECONDS,
        delivery_mode="dev_fallback",
        dev_code=code,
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
        _precheck_invite_or_admission(db, email, invite_raw)

    await run_in_db(_precheck_admission)

    # Record failed OTP attempt persistently before entering the registration transaction.
    def _precheck_otp_attempt(db: Session) -> None:
        import hmac as _hmac
        import re as _re

        clean_code = payload.verification_code.strip()
        if not _re.fullmatch(r"\d{6}", clean_code):
            raise AppError(400, "OTP_INVALID", "请输入 6 位数字邮箱验证码")
        with atomic_write_tx(db):
            row = db.scalar(
                select(EmailVerificationCode)
                .where(
                    EmailVerificationCode.email == email,
                    EmailVerificationCode.purpose == "register",
                    EmailVerificationCode.used_at.is_(None),
                )
                .order_by(EmailVerificationCode.id.desc())
                .limit(1)
            )
            if row is None:
                raise AppError(400, "OTP_NOT_FOUND", "请先获取邮箱验证码")
            exp = parse_utc_iso(row.expires_at)
            if exp is not None and exp <= utc_now():
                raise AppError(400, "OTP_EXPIRED", "邮箱验证码已过期，请重新发送")
            if int(row.attempts or 0) >= OTP_MAX_ATTEMPTS:
                raise AppError(400, "OTP_TOO_MANY_ATTEMPTS", "验证码错误次数过多，请重新获取")
            expected = hash_otp_code(email, clean_code, purpose="register")
            if not _hmac.compare_digest(row.code_hash, expected):
                db.execute(
                    update(EmailVerificationCode)
                    .where(EmailVerificationCode.id == row.id)
                    .values(attempts=EmailVerificationCode.attempts + 1)
                )
                # Commit attempt increment before raising error
                db.commit()
                raise AppError(400, "OTP_INVALID", "邮箱验证码不正确")

    await run_in_db(_precheck_otp_attempt)

    pw_hash = await hash_password_async(payload.password)
    clean_nick = payload.nickname.strip()[:60] or email.split("@", 1)[0]

    def _commit_register(db: Session) -> tuple[UserProfile, str, int]:
        with atomic_write_tx(db):
            if db.scalar(select(User.id).where(User.email == email)) is not None:
                raise AppError(409, "AUTH_EMAIL_EXISTS", "该邮箱已注册")

            validate_email_domain_policy(db, email)
            verify_and_consume_otp_atomic(
                db,
                email,
                payload.verification_code,
                purpose="register",
            )

            policy = get_admission_policy(db)
            invite_required = bool(policy["invite_code_required"])
            inviter_id: int | None = None
            if invite_raw:
                invite = consume_invite_code_atomic(db, invite_raw)
                inviter_id = invite.created_by
            else:
                wl = db.scalar(select(EmailWhitelist).where(EmailWhitelist.email == email))
                if wl and not wl.used:
                    consumed_wl = consume_whitelist_atomic(db, email)
                    inviter_id = consumed_wl.created_by
                elif invite_required:
                    raise AppError(
                        403,
                        "AUTH_ADMISSION_REQUIRED",
                        "当前站点开启了邀请码准入，请填写有效邀请码",
                    )

            from app.services.ledger import get_setting_int

            default_slots = max(0, get_setting_int(db, "default_user_slots", 2))
            now_ts = utc_iso()
            user = User(
                email=email,
                password_hash=pw_hash,
                nickname=clean_nick,
                role="user",
                status="normal",
                points_balance=0,
                points_spent=0,
                slot_total=default_slots,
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

            bonus_enabled, bonus_points = get_register_bonus_config(db)
            if bonus_enabled and bonus_points > 0:
                from app.api.notifications import push_notification
                from app.services.ledger import credit_points

                credit_points(
                    db,
                    user.id,
                    bonus_points,
                    "register_bonus",
                    ref_id=f"register:{user.id}",
                    op_label="SYSTEM",
                    idempotency_key=f"register_bonus:{user.id}",
                    note=f"新用户注册奖励 (+{bonus_points / 100:.2f} PTS)",
                )
                push_notification(
                    db,
                    user.id,
                    kind="points",
                    title="新用户注册奖励到账",
                    body=f"欢迎加入！已自动赠送 {bonus_points / 100:.2f} PTS 注册积分。",
                )
                db.refresh(user)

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


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


@router.post("/change-password", response_model=ActionMessageResponse, operation_id="authChangePassword")
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    user: User = Depends(get_current_user_async),
) -> ActionMessageResponse:
    if payload.current_password == payload.new_password:
        raise AppError(400, "PASSWORD_UNCHANGED", "新密码不能与当前密码相同")
    ok = await verify_password_async(payload.current_password, user.password_hash)
    if not ok:
        raise AppError(400, "INVALID_CURRENT_PASSWORD", "当前密码不正确")
    new_hash = await hash_password_async(payload.new_password)

    def _update(db: Session) -> tuple[str, str]:
        with atomic_write_tx(db):
            row = db.get(User, user.id)
            if not row:
                raise AppError(401, "AUTH_REQUIRED", "用户不存在")
            row.password_hash = new_hash
            row.token_version = int(row.token_version or 0) + 1
            row.must_change_password = False
            row.temp_password_expires_at = None
            db.flush()
            access, _ = create_access_token(row.id, row.role, row.token_version)
            refresh, _ = create_refresh_token(row.id, row.role, row.token_version)
            return access, refresh

    access, refresh = await run_in_db(_update)
    set_auth_cookies(response, access, refresh)
    return ActionMessageResponse(ok=True, message="密码修改成功，其他设备已自动下线")


@router.post("/reset-password", response_model=ActionMessageResponse, operation_id="authResetPassword")
async def reset_password_with_otp(payload: ResetPasswordRequest) -> ActionMessageResponse:
    """Self-service password reset via 6-digit email OTP (purpose='reset_password')."""
    email = payload.email
    code = payload.verification_code.strip()
    new_hash = await hash_password_async(payload.new_password)

    def _commit(db: Session) -> None:
        with atomic_write_tx(db):
            verify_and_consume_otp_atomic(db, email, code, purpose="reset_password")
            row = db.scalar(select(User).where(User.email == email))
            if not row or row.status != "normal":
                raise AppError(400, "OTP_INVALID", "验证码无效或已过期")
            row.password_hash = new_hash
            row.token_version = int(row.token_version or 1) + 1
            row.must_change_password = False
            row.temp_password_expires_at = None
            db.flush()

    await run_in_db(_commit)
    return ActionMessageResponse(ok=True, message="密码重置成功，请使用新密码登录（旧会话已全部下线）")
