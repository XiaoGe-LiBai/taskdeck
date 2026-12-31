"""Tests for email OTP registration, configurable invite requirement, and domain suffix policy."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.config import get_settings
from app.models import EmailVerificationCode, InviteCode
from tests.conftest import login_admin, seed_email_otp


def test_public_config_defaults(client: TestClient) -> None:
    res = client.get("/api/auth/public-config")
    assert res.status_code == 200
    data = res.json()
    assert data["invite_code_required"] is False
    assert data["email_domain_mode"] == "all"
    assert data["password_min_length"] == 8
    assert data["smtp_configured"] is False


def test_send_otp_fails_honestly_without_smtp_in_prod(client: TestClient) -> None:
    res = client.post("/api/auth/send-email-code", json={"email": "alice@qq.com"})
    assert res.status_code == 503
    assert res.json()["code"] == "SMTP_NOT_CONFIGURED"


def test_dev_fallback_otp_hashed_cooldown_and_optional_invite_register(
    app, monkeypatch
) -> None:
    monkeypatch.setenv("TASKDECK_DEV_OTP_EXPOSE", "true")
    get_settings.cache_clear()

    with TestClient(app) as tc:
        # 1. Send OTP in dev fallback mode
        r1 = tc.post("/api/auth/send-email-code", json={"email": "newuser@qq.com"})
        assert r1.status_code == 200
        j1 = r1.json()
        assert j1["delivery_mode"] == "dev_fallback"
        code = j1["dev_code"]
        assert len(code) == 6 and code.isdigit()

        # Verify plaintext code is NEVER stored in DB
        with core_db.SessionLocal() as db:
            row = db.scalar(
                select(EmailVerificationCode).where(
                    EmailVerificationCode.email == "newuser@qq.com"
                )
            )
            assert row is not None
            assert row.code_hash != code
            assert len(row.code_hash) == 64

        # 2. Immediate resend hits 60s cooldown (429)
        r2 = tc.post("/api/auth/send-email-code", json={"email": "newuser@qq.com"})
        assert r2.status_code == 429
        assert r2.json()["code"] == "OTP_RATE_LIMITED"

        # 3. Wrong OTP fails & increments attempts
        bad = tc.post(
            "/api/auth/register",
            json={
                "email": "newuser@qq.com",
                "password": "StrongPassword123!",
                "verification_code": "000000" if code != "000000" else "999999",
            },
        )
        assert bad.status_code == 400
        assert bad.json()["code"] == "OTP_INVALID"
        with core_db.SessionLocal() as db:
            row = db.scalar(
                select(EmailVerificationCode).where(
                    EmailVerificationCode.email == "newuser@qq.com"
                )
            )
            assert row.attempts == 1

        # 4. Register with NO invite code succeeds (default invite_code_required=false)
        ok = tc.post(
            "/api/auth/register",
            json={
                "email": "newuser@qq.com",
                "password": "StrongPassword123!",
                "verification_code": code,
                "nickname": "NewUser",
            },
        )
        assert ok.status_code == 201
        assert ok.json()["user"]["email"] == "newuser@qq.com"


def test_invite_required_precheck_without_consuming_and_domain_policy(
    app, monkeypatch
) -> None:
    monkeypatch.setenv("TASKDECK_DEV_OTP_EXPOSE", "true")
    get_settings.cache_clear()

    with TestClient(app) as tc:
        _, admin_hdrs = login_admin(tc)

        # Admin enables invite_code_required=true and email_domain_mode=whitelist with qq.com
        empty_wl = tc.put(
            "/api/admin/settings",
            headers=admin_hdrs,
            json={"settings": {"email_domain_mode": "whitelist", "email_domain_whitelist": ""}},
        )
        assert empty_wl.status_code == 400

        upd = tc.put(
            "/api/admin/settings",
            headers=admin_hdrs,
            json={
                "settings": {
                    "invite_code_required": "true",
                    "email_domain_mode": "whitelist",
                    "email_domain_whitelist": "qq.com, 163.com",
                    "email_domain_blacklist": "spam.qq.com",
                }
            },
        )
        assert upd.status_code == 200
        assert tc.get("/api/auth/public-config").json()["invite_code_required"] is True

        # Spoofed domain evilqq.com and blacklisted subdomain spam.qq.com blocked
        assert (
            tc.post("/api/auth/send-email-code", json={"email": "a@evilqq.com"}).status_code == 403
        )
        assert (
            tc.post("/api/auth/send-email-code", json={"email": "a@spam.qq.com"}).status_code == 403
        )

        # Create single-use invite code
        inv = tc.post(
            "/api/admin/invites",
            headers=admin_hdrs,
            json={"kind": "single", "max_uses": 1},
        ).json()["code"]

        # Safe subdomain mail.qq.com allowed; send OTP pre-checks invite WITHOUT consuming it
        otp_res = tc.post(
            "/api/auth/send-email-code",
            json={"email": "sub@mail.qq.com", "invite_code": inv},
        )
        assert otp_res.status_code == 200
        code = otp_res.json()["dev_code"]

        with core_db.SessionLocal() as db:
            inv_row = db.scalar(select(InviteCode).where(InviteCode.code == inv))
            assert inv_row.used_count == 0

        # Complete registration -> invite consumed atomically
        reg = tc.post(
            "/api/auth/register",
            json={
                "email": "sub@mail.qq.com",
                "password": "StrongPassword123!",
                "verification_code": code,
                "invite_code": inv,
            },
        )
        assert reg.status_code == 201
        with core_db.SessionLocal() as db:
            inv_row = db.scalar(select(InviteCode).where(InviteCode.code == inv))
            assert inv_row.used_count == 1
            assert inv_row.status == "exhausted"

        # Whitelisted email can register without invite code even when invite_code_required=true
        wl = tc.post(
            "/api/admin/whitelist",
            headers=admin_hdrs,
            json={"email": "vip@163.com"},
        )
        assert wl.status_code in (200, 201)
        wl_otp = seed_email_otp("vip@163.com")
        wl_reg = tc.post(
            "/api/auth/register",
            json={
                "email": "vip@163.com",
                "password": "StrongPassword123!",
                "verification_code": wl_otp,
            },
        )
        assert wl_reg.status_code == 201
