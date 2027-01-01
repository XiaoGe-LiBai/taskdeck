"""Email OTP hashing, SMTP config/sending, register bonus config, admission policy, and domain suffix rules."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import decrypt_smtp_secret, get_email_otp_hmac_key
from app.core.db import utc_iso, utc_now
from app.core.errors import AppError
from app.core.redact import redact_text
from app.models import EmailVerificationCode, SystemSetting
from app.services.vip import parse_utc_iso

OTP_TTL_SECONDS = 300  # 5 minutes
OTP_MAX_ATTEMPTS = 5
REGISTER_BONUS_MAX_POINTS = 100_000
SMTP_SEND_TIMEOUT_SECONDS = 10

SMTP_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "smtp_enabled",
        "smtp_host",
        "smtp_port",
        "smtp_security",
        "smtp_username",
        "smtp_password_enc",
        "smtp_from_email",
        "smtp_from_name",
    }
)

_DOMAIN_LABEL_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)


@dataclass(frozen=True)
class EffectiveSmtpConfig:
    enabled: bool
    host: str
    port: int
    security: Literal["ssl", "starttls", "none"]
    username: str
    password: str
    from_email: str
    from_name: str
    source: Literal["db", "env", "none"]
    has_password: bool = False
    password_degraded: bool = False

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.host and self.from_email and not self.password_degraded)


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


def get_register_bonus_config(db: Session) -> tuple[bool, int]:
    enabled = parse_bool_setting(_get_setting(db, "register_bonus_enabled", "false"), False)
    raw_pts = _get_setting(db, "register_bonus_points", "0")
    try:
        pts = int(raw_pts)
    except (TypeError, ValueError):
        pts = 0
    pts = max(0, min(REGISTER_BONUS_MAX_POINTS, pts))
    return enabled, pts


def load_effective_smtp_config(db: Session) -> EffectiveSmtpConfig:
    """Load effective SMTP configuration: DB settings take priority over .env defaults."""
    settings = get_settings()
    site_name = _get_setting(db, "site_name", settings.app_name)

    db_rows = {
        r.key: (r.value or "").strip()
        for r in db.scalars(
            select(SystemSetting).where(SystemSetting.key.in_(SMTP_SETTING_KEYS))
        ).all()
    }
    has_db_config = any(
        k in db_rows for k in ("smtp_enabled", "smtp_host", "smtp_from_email", "smtp_username")
    )

    if has_db_config:
        enabled = parse_bool_setting(db_rows.get("smtp_enabled", "false"), False)
        host = db_rows.get("smtp_host", "")
        try:
            port = int(db_rows.get("smtp_port", "465") or 465)
        except ValueError:
            port = 465
        port = max(1, min(65535, port))
        sec_raw = db_rows.get("smtp_security", "ssl").lower()
        security: Literal["ssl", "starttls", "none"] = (
            sec_raw if sec_raw in ("ssl", "starttls", "none") else "ssl"  # type: ignore[assignment]
        )
        username = db_rows.get("smtp_username", "")
        enc_pw = db_rows.get("smtp_password_enc", "")
        dec = decrypt_smtp_secret(enc_pw) if enc_pw else None
        password = (dec.value or "") if dec is not None else ""
        degraded = bool(dec.degraded) if dec is not None else False
        from_email = db_rows.get("smtp_from_email", "") or username
        from_name = db_rows.get("smtp_from_name", "") or site_name
        return EffectiveSmtpConfig(
            enabled=enabled,
            host=host,
            port=port,
            security=security,
            username=username,
            password=password,
            from_email=from_email,
            from_name=from_name,
            source="db",
            has_password=bool(enc_pw),
            password_degraded=degraded,
        )

    if settings.smtp_configured():
        host = settings.smtp_host.strip()
        port = max(1, min(65535, int(settings.smtp_port or 465)))
        use_ssl = settings.smtp_use_ssl if settings.smtp_use_ssl is not None else (port == 465)
        security_env: Literal["ssl", "starttls", "none"] = "ssl" if use_ssl else "starttls"
        from_email = (settings.smtp_sender or settings.smtp_user).strip()
        username = (settings.smtp_user or from_email).strip()
        password = settings.smtp_password.strip()
        return EffectiveSmtpConfig(
            enabled=True,
            host=host,
            port=port,
            security=security_env,
            username=username,
            password=password,
            from_email=from_email,
            from_name=site_name,
            source="env",
            has_password=bool(password),
            password_degraded=False,
        )

    return EffectiveSmtpConfig(
        enabled=False,
        host="",
        port=465,
        security="ssl",
        username="",
        password="",
        from_email="",
        from_name=site_name,
        source="none",
        has_password=False,
        password_degraded=False,
    )


def get_public_auth_config(db: Session) -> dict:
    policy = get_admission_policy(db)
    settings = get_settings()
    smtp_cfg = load_effective_smtp_config(db)
    bonus_enabled, bonus_points = get_register_bonus_config(db)
    return {
        "invite_code_required": policy["invite_code_required"],
        "email_domain_mode": policy["email_domain_mode"],
        "smtp_configured": smtp_cfg.is_configured,
        "email_otp_enabled": True,
        "password_min_length": 8,
        "site_name": _get_setting(db, "site_name", settings.app_name),
        "register_bonus_enabled": bonus_enabled,
        "register_bonus_points": bonus_points,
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


def _format_from_header(from_name: str, from_email: str) -> str:
    clean_email = (from_email or "").strip()
    clean_name = (from_name or "").replace("\r", "").replace("\n", "").strip()
    if clean_name:
        return formataddr((clean_name, clean_email))
    return clean_email


def _redact_smtp_error(exc: Exception, secret_password: str = "") -> str:
    raw = str(exc)
    if secret_password:
        raw = raw.replace(secret_password, "***")
    return redact_text(raw)[:180]


def _deliver_smtp_message(
    smtp_cfg: EffectiveSmtpConfig,
    msg: EmailMessage,
    *,
    timeout: int = SMTP_SEND_TIMEOUT_SECONDS,
) -> None:
    if smtp_cfg.security == "ssl":
        with smtplib.SMTP_SSL(smtp_cfg.host, smtp_cfg.port, timeout=timeout) as server:
            if smtp_cfg.username and smtp_cfg.password:
                server.login(smtp_cfg.username, smtp_cfg.password)
            server.send_message(msg)
    elif smtp_cfg.security == "starttls":
        with smtplib.SMTP(smtp_cfg.host, smtp_cfg.port, timeout=timeout) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            if smtp_cfg.username and smtp_cfg.password:
                server.login(smtp_cfg.username, smtp_cfg.password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_cfg.host, smtp_cfg.port, timeout=timeout) as server:
            server.ehlo()
            if smtp_cfg.username and smtp_cfg.password:
                server.login(smtp_cfg.username, smtp_cfg.password)
            server.send_message(msg)


def send_otp_email_sync(
    to_email: str,
    code: str,
    *,
    smtp_cfg: EffectiveSmtpConfig | None = None,
    site_name: str = "托管鸭",
    ttl_minutes: int = 5,
    purpose: str = "register",
) -> None:
    """Send 6-digit registration or password-reset verification email via stdlib smtplib."""
    cfg = smtp_cfg
    if cfg is None:
        settings = get_settings()
        if settings.smtp_configured():
            port = max(1, min(65535, int(settings.smtp_port or 465)))
            use_ssl = settings.smtp_use_ssl if settings.smtp_use_ssl is not None else (port == 465)
            sender = (settings.smtp_sender or settings.smtp_user).strip()
            cfg = EffectiveSmtpConfig(
                enabled=True,
                host=settings.smtp_host.strip(),
                port=port,
                security="ssl" if use_ssl else "starttls",
                username=(settings.smtp_user or sender).strip(),
                password=settings.smtp_password.strip(),
                from_email=sender,
                from_name=site_name,
                source="env",
                has_password=bool(settings.smtp_password.strip()),
            )
    if cfg is None or not cfg.is_configured:
        raise AppError(
            503,
            "SMTP_NOT_CONFIGURED",
            "邮件服务未配置，无法发送验证码",
        )

    is_reset = purpose == "reset_password"
    action_label = "找回/重置密码" if is_reset else "邮箱注册"
    header_tag = "PASSWORD RESET" if is_reset else "EMAIL VERIFICATION"

    msg = EmailMessage()
    msg["Subject"] = f"[{site_name}] {action_label}验证码：{code}"
    msg["From"] = _format_from_header(cfg.from_name or site_name, cfg.from_email)
    msg["To"] = to_email
    msg.set_content(
        f"您好！\n\n您的 {site_name} {action_label}验证码为：{code}\n"
        f"验证码 {ttl_minutes} 分钟内有效，单次使用后失效，请勿泄露给他人。\n\n"
        f"如非本人操作，请忽略本邮件。"
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Inter,system-ui,sans-serif;background:#F4F2EE;padding:24px;">
          <div style="max-width:440px;margin:0 auto;background:#FFFFFF;border-radius:20px;padding:28px;border:1px solid rgba(0,0,0,0.06);">
            <div style="font-family:monospace;font-size:11px;letter-spacing:0.12em;color:#9A9A9F;">{header_tag}</div>
            <h2 style="margin:8px 0 12px;color:#141414;font-size:18px;">{site_name} {action_label}验证码</h2>
            <p style="margin:0 0 18px;color:#6B6B70;font-size:13px;line-height:1.6;">
              请在页面输入以下 6 位验证码完成验证（{ttl_minutes} 分钟内有效，仅限使用一次）：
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
        _deliver_smtp_message(cfg, msg, timeout=SMTP_SEND_TIMEOUT_SECONDS)
    except Exception as exc:
        raise AppError(
            502,
            "SMTP_SEND_FAILED",
            f"验证码邮件发送失败，请稍后重试 ({type(exc).__name__})",
        ) from exc


def send_test_email_sync(
    smtp_cfg: EffectiveSmtpConfig,
    to_email: str,
    *,
    site_name: str = "托管鸭",
) -> None:
    """Send a diagnostic test email via configured SMTP with timeout & redacted error output."""
    if not smtp_cfg.is_configured:
        raise AppError(
            503,
            "SMTP_NOT_CONFIGURED",
            "邮件服务未配置或未启用，请先填写发件服务器与发件邮箱并启用",
        )

    msg = EmailMessage()
    msg["Subject"] = f"[{site_name}] 发件邮箱配置测试"
    msg["From"] = _format_from_header(smtp_cfg.from_name or site_name, smtp_cfg.from_email)
    msg["To"] = to_email
    msg.set_content(
        f"您好！\n\n这是一封来自 {site_name} 管理后台的 SMTP 测试邮件。\n"
        f"如果您收到此邮件，说明当前发件配置（{smtp_cfg.host}:{smtp_cfg.port} / {smtp_cfg.security}）已正常工作。"
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Inter,system-ui,sans-serif;background:#F4F2EE;padding:24px;">
          <div style="max-width:440px;margin:0 auto;background:#FFFFFF;border-radius:20px;padding:28px;border:1px solid rgba(0,0,0,0.06);">
            <div style="font-family:monospace;font-size:11px;letter-spacing:0.12em;color:#9A9A9F;">SMTP TEST</div>
            <h2 style="margin:8px 0 12px;color:#141414;font-size:18px;">{site_name} 发件测试成功</h2>
            <p style="margin:0;color:#6B6B70;font-size:13px;line-height:1.6;">
              当前发件服务器 <strong>{smtp_cfg.host}:{smtp_cfg.port}</strong>（{smtp_cfg.security.upper()}）已验证通过，可用于发送注册与找回密码验证码。
            </p>
          </div>
        </div>
        """,
        subtype="html",
    )

    try:
        _deliver_smtp_message(smtp_cfg, msg, timeout=SMTP_SEND_TIMEOUT_SECONDS)
    except Exception as exc:
        detail = _redact_smtp_error(exc, smtp_cfg.password)
        raise AppError(
            502,
            "SMTP_TEST_FAILED",
            f"测试邮件发送失败 ({type(exc).__name__}): {detail}" if detail else f"测试邮件发送失败 ({type(exc).__name__})",
        ) from exc
