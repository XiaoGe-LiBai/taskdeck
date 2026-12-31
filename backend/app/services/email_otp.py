"""Email OTP hashing, SMTP sending, admission config, and domain suffix policy."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import get_email_otp_hmac_key
from app.core.db import utc_iso, utc_now
from app.core.errors import AppError
from app.models import EmailVerificationCode, SystemSetting
from app.services.vip import parse_utc_iso

OTP_TTL_SECONDS = 300  # 5 minutes
OTP_MAX_ATTEMPTS = 5
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def _get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.get(SystemSetting, key)
    if row is None or row.value is None:
        return default
    return str(row.value).strip()


def parse_bool_setting(raw: str, default: bool = False) -> bool:
    val = (raw or "").strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off"):
        return False
    return default


def parse_domain_list(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    items: list[str]
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            items = [str(x) for x in parsed] if isinstance(parsed, list) else []
        except ValueError:
            items = re.split(r"[\s,;，；]+", text)
    else:
        items = re.split(r"[\s,;，；]+", text)

    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        d = item.strip().lower().lstrip("@").lstrip(".")
        if not d or d in seen:
            continue
        if _DOMAIN_LABEL_RE.match(d):
            seen.add(d)
            result.append(d)
    return result


def normalize_domain_list_input(raw: str) -> str:
    domains = parse_domain_list(raw)
    return ",".join(domains)


def extract_email_domain(email: str) -> str:
    parts = (email or "").strip().lower().rsplit("@", 1)
    return parts[1].strip() if len(parts) == 2 else ""


def domain_matches(email_domain: str, rules: list[str]) -> bool:
    """Exact domain or safe subdomain match ONLY (prevents evilqq.com matching qq.com)."""
    d = (email_domain or "").strip().lower()
    if not d:
        return False
    for rule in rules:
        r = rule.strip().lower().lstrip(".")
        if not r:
            continue
        if d == r or d.endswith("." + r):
            return True
    return False


def get_admission_policy(db: Session) -> dict:
    invite_required = parse_bool_setting(_get_setting(db, "invite_code_required", "false"), False)
    mode_raw = _get_setting(db, "email_domain_mode", "all").lower()
    mode: Literal["all", "whitelist", "blacklist"] = (
        mode_raw if mode_raw in ("all", "whitelist", "blacklist") else "all"  # type: ignore[assignment]
    )
    whitelist = parse_domain_list(_get_setting(db, "email_domain_whitelist", ""))
    blacklist = parse_domain_list(_get_setting(db, "email_domain_blacklist", ""))
    return {
        "invite_code_required": invite_required,
        "email_domain_mode": mode,
        "email_domain_whitelist": whitelist,
        "email_domain_blacklist": blacklist,
    }


def get_public_auth_config(db: Session) -> dict:
    policy = get_admission_policy(db)
    settings = get_settings()
    return {
        "invite_code_required": policy["invite_code_required"],
        "email_domain_mode": policy["email_domain_mode"],
        "smtp_configured": settings.smtp_configured(),
        "email_otp_enabled": True,
        "password_min_length": 8,
        "site_name": _get_setting(db, "site_name", settings.app_name),
    }


def validate_email_domain_policy(db: Session, email: str) -> None:
    policy = get_admission_policy(db)
    domain = extract_email_domain(email)
    if not domain:
        raise AppError(400, "INVALID_EMAIL", "邮箱格式不正确")

    mode = policy["email_domain_mode"]
    whitelist: list[str] = policy["email_domain_whitelist"]
    blacklist: list[str] = policy["email_domain_blacklist"]

    # Blacklist blocks in all modes when configured (including 'all' mode).
    if blacklist and domain_matches(domain, blacklist):
        raise AppError(403, "EMAIL_DOMAIN_NOT_ALLOWED", "当前邮箱后缀不支持注册")

    if mode == "whitelist":
        if not whitelist or not domain_matches(domain, whitelist):
            raise AppError(403, "EMAIL_DOMAIN_NOT_ALLOWED", "当前邮箱后缀不支持注册")


def generate_otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp_code(email: str, code: str, purpose: str = "register") -> str:
    key = get_email_otp_hmac_key()
    msg = f"{purpose.strip().lower()}:{email.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def otp_expiry_iso(ttl_seconds: int = OTP_TTL_SECONDS) -> str:
    return utc_iso(utc_now() + timedelta(seconds=ttl_seconds))


def verify_and_consume_otp_atomic(
    db: Session,
    email: str,
    code: str,
    *,
    purpose: str = "register",
) -> None:
    """Verify latest unused 6-digit OTP and atomically consume it inside atomic_write_tx."""
    clean_email = email.strip().lower()
    clean_code = code.strip()
    if not re.fullmatch(r"\d{6}", clean_code):
        raise AppError(400, "OTP_INVALID", "请输入 6 位数字邮箱验证码")

    row = db.scalar(
        select(EmailVerificationCode)
        .where(
            EmailVerificationCode.email == clean_email,
            EmailVerificationCode.purpose == purpose,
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

    expected = hash_otp_code(clean_email, clean_code, purpose=purpose)
    if not hmac.compare_digest(row.code_hash, expected):
        db.execute(
            update(EmailVerificationCode)
            .where(EmailVerificationCode.id == row.id)
            .values(attempts=EmailVerificationCode.attempts + 1)
        )
        # Note: caller may commit or rollback; we still want clear error.
        raise AppError(400, "OTP_INVALID", "邮箱验证码不正确")

    res = db.execute(
        update(EmailVerificationCode)
        .where(
            EmailVerificationCode.id == row.id,
            EmailVerificationCode.used_at.is_(None),
        )
        .values(used_at=utc_iso())
    )
    if res.rowcount != 1:
        raise AppError(400, "OTP_ALREADY_USED", "邮箱验证码已失效，请重新获取")


def send_otp_email_sync(
    to_email: str,
    code: str,
    *,
    site_name: str = "托管鸭",
    ttl_minutes: int = 5,
) -> None:
    """Send 6-digit registration verification email via stdlib smtplib."""
    settings = get_settings()
    if not settings.smtp_configured():
        raise AppError(
            503,
            "SMTP_NOT_CONFIGURED",
            "邮件服务尚未配置，无法发送验证码",
        )

    host = settings.smtp_host.strip()
    port = int(settings.smtp_port or 465)
    sender = (settings.smtp_sender or settings.smtp_user).strip()
    username = (settings.smtp_user or sender).strip()
    password = settings.smtp_password.strip()
    use_ssl = settings.smtp_use_ssl if settings.smtp_use_ssl is not None else (port == 465)

    msg = EmailMessage()
    msg["Subject"] = f"[{site_name}] 邮箱注册验证码：{code}"
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(
        f"您好！\n\n您的 {site_name} 注册验证码为：{code}\n"
        f"验证码 {ttl_minutes} 分钟内有效，单次使用后失效，请勿泄露给他人。\n\n"
        f"如非本人操作，请忽略本邮件。"
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Inter,system-ui,sans-serif;background:#F4F2EE;padding:24px;">
          <div style="max-width:440px;margin:0 auto;background:#FFFFFF;border-radius:20px;padding:28px;border:1px solid rgba(0,0,0,0.06);">
            <div style="font-family:monospace;font-size:11px;letter-spacing:0.12em;color:#9A9A9F;">EMAIL VERIFICATION</div>
            <h2 style="margin:8px 0 12px;color:#141414;font-size:18px;">{site_name} 注册验证码</h2>
            <p style="margin:0 0 18px;color:#6B6B70;font-size:13px;line-height:1.6;">
              请在注册页面输入以下 6 位验证码完成邮箱验证（{ttl_minutes} 分钟内有效，仅限使用一次）：
            </p>
            <div style="background:#18181B;color:#FFFFFF;font-family:monospace;font-size:28px;font-weight:600;letter-spacing:0.28em;text-align:center;border-radius:14px;padding:16px 0;">
              {code}
            </div>
            <p style="margin:18px 0 0;color:#9A9A9F;font-size:12px;">如非本人操作，请忽略本邮件。</p>
          </div>
        </div>
        """,
        subtype="html",
    )

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(username, password)
                server.send_message(msg)
    except Exception as exc:
        raise AppError(
            502,
            "SMTP_SEND_FAILED",
            f"验证码邮件发送失败，请稍后重试 ({type(exc).__name__})",
        ) from exc
