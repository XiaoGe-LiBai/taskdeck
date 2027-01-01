"""Tests for activity mini_program_link, HKDF SMTP admin config, and new-user register bonus."""
from __future__ import annotations

import smtplib
from email.header import decode_header
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.crypto import (
    CARD_HMAC_INFO,
    ENDPOINT_FERNET_INFO,
    SMTP_FERNET_INFO,
    decrypt_secret,
    decrypt_smtp_secret,
    encrypt_smtp_secret,
)
from app.models import AuditLog, PointsTransaction, SystemSetting
from tests.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    auth_headers,
    create_invite_and_register,
    login_admin,
    seed_email_otp,
)


def _decode_mime_header(raw: str) -> str:
    parts = decode_header(raw)
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


def test_mini_program_link_crud_normalization_and_length_limit(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(client, admin_hdrs, "minilink_u1@test.local")

    # Reject > 1000 chars
    too_long = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "mini_too_long",
            "name": "超长链接测试",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "mini_program_link": "a" * 1001,
        },
    )
    assert too_long.status_code == 422

    # Create with multi-line link (including blank lines and CRLF)
    raw_links = "  #小程序://ioiMALL/73YBI8s51wg6BNw  \r\n\r\n  #小程序://Anta/AbCdEf12345  \n"
    created = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "mini_ok_act",
            "name": "小程序链接活动",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "points_cost": 150,
            "priority_cost": 50,
            "mini_program_link": raw_links,
        },
    )
    assert created.status_code == 201, created.text
    act = created.json()
    expected = "#小程序://ioiMALL/73YBI8s51wg6BNw\n#小程序://Anta/AbCdEf12345"
    assert act["mini_program_link"] == expected

    # Visible to friend on /api/activities
    friend_list = client.get("/api/activities", headers=user_hdrs)
    assert friend_list.status_code == 200
    found = next(item for item in friend_list.json()["items"] if item["project_key"] == "mini_ok_act")
    assert found["mini_program_link"] == expected

    # Clear link via update
    cleared = client.put(
        f"/api/admin/activities/{act['id']}",
        headers=admin_hdrs,
        json={"mini_program_link": "   \n  "},
    )
    assert cleared.status_code == 200
    assert cleared.json()["mini_program_link"] is None


def test_smtp_hkdf_subkey_isolation() -> None:
    assert len({ENDPOINT_FERNET_INFO, SMTP_FERNET_INFO, CARD_HMAC_INFO}) == 3
    ct = encrypt_smtp_secret("MySuperAuthCode123", secret_key="master-key-for-hkdf-test-32-bytes")
    assert ct is not None
    # Endpoint Fernet MUST fail to decrypt SMTP ciphertext
    wrong = decrypt_secret(ct, secret_key="master-key-for-hkdf-test-32-bytes")
    assert wrong.degraded is True
    assert wrong.value is None
    # SMTP Fernet succeeds
    right = decrypt_smtp_secret(ct, secret_key="master-key-for-hkdf-test-32-bytes")
    assert right.degraded is False
    assert right.value == "MySuperAuthCode123"


def test_smtp_admin_config_mask_clear_priority_test_and_otp(
    client: TestClient,
    monkeypatch,
) -> None:
    _, admin_hdrs = login_admin(client)

    # 1) Unconfigured: public-config shows false and send-email-code returns 503
    pub0 = client.get("/api/auth/public-config")
    assert pub0.status_code == 200
    assert pub0.json()["smtp_configured"] is False

    otp_fail = client.post(
        "/api/auth/send-email-code",
        json={"email": "newfriend@test.local", "purpose": "register"},
    )
    assert otp_fail.status_code == 503
    assert otp_fail.json()["code"] == "SMTP_NOT_CONFIGURED"

    # Generic PUT /api/admin/settings blocks direct smtp_* writes
    blocked = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"smtp_password_enc": "plaintext"}},
    )
    assert blocked.status_code == 400

    # 2) Save DB SMTP config via dedicated endpoint
    secret_pw = "SMTP_SECRET_AUTH_998877"
    save_res = client.put(
        "/api/admin/settings/smtp",
        headers=admin_hdrs,
        json={
            "enabled": True,
            "host": "smtp.example.test",
            "port": 465,
            "security": "ssl",
            "username": "bot@example.test",
            "password": secret_pw,
            "from_email": "noreply@example.test",
            "from_name": "托管鸭发件",
        },
    )
    assert save_res.status_code == 200, save_res.text
    saved = save_res.json()
    assert saved["enabled"] is True
    assert saved["source"] == "db"
    assert saved["effective_configured"] is True
    assert saved["has_password"] is True
    assert secret_pw not in str(saved)
    assert "****" in saved["password_mask"]

    # Generic GET /api/admin/settings must NOT expose smtp_password_enc
    generic_get = client.get("/api/admin/settings", headers=admin_hdrs)
    assert generic_get.status_code == 200
    keys = {item["key"] for item in generic_get.json()["items"]}
    assert "smtp_password_enc" not in keys
    assert secret_pw not in generic_get.text

    # Audit log must NOT contain plaintext SMTP password
    with core_db.SessionLocal() as db:
        logs = db.scalars(
            select(AuditLog).where(AuditLog.action == "admin.settings.smtp.update")
        ).all()
        assert len(logs) >= 1
        for log in logs:
            assert secret_pw not in (log.before_summary or "")
            assert secret_pw not in (log.after_summary or "")

        enc_row = db.get(SystemSetting, "smtp_password_enc")
        assert enc_row is not None
        assert secret_pw not in enc_row.value
        assert decrypt_smtp_secret(enc_row.value).value == secret_pw

    # 3) Blank password preserves existing password
    keep_res = client.put(
        "/api/admin/settings/smtp",
        headers=admin_hdrs,
        json={
            "enabled": True,
            "host": "smtp.example.test",
            "port": 465,
            "security": "ssl",
            "username": "bot@example.test",
            "password": "",
            "from_email": "noreply@example.test",
            "from_name": "托管鸭发件",
        },
    )
    assert keep_res.status_code == 200
    assert keep_res.json()["has_password"] is True

    # 4) Mock smtplib.SMTP_SSL to verify test email + OTP email + From header + rate limit
    sent_messages: list[dict[str, Any]] = []

    class FakeSMTPSSL:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            self.logged_in: tuple[str, str] | None = None

        def __enter__(self) -> "FakeSMTPSSL":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            self.logged_in = (user, password)

        def send_message(self, msg) -> None:
            sent_messages.append(
                {
                    "host": self.host,
                    "port": self.port,
                    "login": self.logged_in,
                    "from": _decode_mime_header(str(msg["From"])),
                    "to": str(msg["To"]),
                    "subject": _decode_mime_header(str(msg["Subject"])),
                }
            )

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)

    # Send test email
    test_res = client.post(
        "/api/admin/settings/smtp/test",
        headers=admin_hdrs,
        json={"to_email": "qa@example.test"},
    )
    assert test_res.status_code == 200, test_res.text
    assert test_res.json()["ok"] is True
    assert test_res.json()["source"] == "db"
    assert len(sent_messages) == 1
    assert sent_messages[0]["login"] == ("bot@example.test", secret_pw)
    assert "托管鸭发件" in sent_messages[0]["from"]
    assert "noreply@example.test" in sent_messages[0]["from"]

    # Send OTP via DB SMTP config
    otp_ok = client.post(
        "/api/auth/send-email-code",
        json={"email": "newfriend2@test.local", "purpose": "register"},
    )
    assert otp_ok.status_code == 200, otp_ok.text
    assert otp_ok.json()["delivery_mode"] == "smtp"
    assert otp_ok.json()["dev_code"] is None
    assert len(sent_messages) == 2
    assert sent_messages[1]["to"] == "newfriend2@test.local"
    assert "noreply@example.test" in sent_messages[1]["from"]

    # Rate limit on test email (1 already sent + 4 more = 5 allowed, 6th returns 429)
    for _ in range(4):
        r = client.post(
            "/api/admin/settings/smtp/test",
            headers=admin_hdrs,
            json={"to_email": "qa@example.test"},
        )
        assert r.status_code == 200
    r6 = client.post(
        "/api/admin/settings/smtp/test",
        headers=admin_hdrs,
        json={"to_email": "qa@example.test"},
    )
    assert r6.status_code == 429
    assert r6.json()["code"] == "SMTP_TEST_RATE_LIMITED"

    # 5) Clear password with clear_fields
    clear_res = client.put(
        "/api/admin/settings/smtp",
        headers=admin_hdrs,
        json={
            "enabled": False,
            "host": "smtp.example.test",
            "port": 465,
            "security": "ssl",
            "username": "bot@example.test",
            "from_email": "noreply@example.test",
            "from_name": "托管鸭发件",
            "clear_fields": ["password"],
        },
    )
    assert clear_res.status_code == 200
    assert clear_res.json()["has_password"] is False
    assert clear_res.json()["password_mask"] == ""
    assert clear_res.json()["effective_configured"] is False


def test_register_bonus_toggle_atomic_credit_and_validation(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)

    # Default disabled
    pub0 = client.get("/api/auth/public-config").json()
    assert pub0["register_bonus_enabled"] is False
    assert pub0["register_bonus_points"] == 0

    # Existing user registered while disabled gets 0
    u_old, _ = create_invite_and_register(client, admin_hdrs, "bonus_old@test.local")
    assert u_old["user"]["points_balance"] == 0

    # Validation: > 100000 rejected, negative rejected, raw bool rejected
    bad_high = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"register_bonus_points": 100001}},
    )
    assert bad_high.status_code == 400
    bad_neg = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"register_bonus_points": -10}},
    )
    assert bad_neg.status_code == 400
    bad_bool = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"register_bonus_enabled": True}},
    )
    assert bad_bool.status_code == 422

    # Enable register bonus = 250 (2.50 PTS)
    upd = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={
            "settings": {
                "register_bonus_enabled": "true",
                "register_bonus_points": 250,
            }
        },
    )
    assert upd.status_code == 200, upd.text

    pub1 = client.get("/api/auth/public-config").json()
    assert pub1["register_bonus_enabled"] is True
    assert pub1["register_bonus_points"] == 250

    # New user receives 250 points atomically in registration
    otp = seed_email_otp("bonus_new@test.local")
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "bonus_new@test.local",
            "password": "UserPass123!",
            "verification_code": otp,
            "nickname": "新人测试",
        },
    )
    assert reg.status_code == 201, reg.text
    new_user = reg.json()["user"]
    assert new_user["points_balance"] == 250

    # Verify points_transactions row
    with core_db.SessionLocal() as db:
        txs = db.scalars(
            select(PointsTransaction).where(
                PointsTransaction.user_id == new_user["id"],
                PointsTransaction.tx_type == "register_bonus",
            )
        ).all()
        assert len(txs) == 1
        assert txs[0].amount == 250
        assert txs[0].balance_after == 250
        assert txs[0].operator_label == "SYSTEM"
        assert txs[0].idempotency_key == f"register_bonus:{new_user['id']}"

        # Old user was NOT retroactively credited
        old_txs = db.scalars(
            select(PointsTransaction).where(
                PointsTransaction.user_id == u_old["user"]["id"],
                PointsTransaction.tx_type == "register_bonus",
            )
        ).all()
        assert len(old_txs) == 0

    # Disable again -> next user gets 0
    upd2 = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"register_bonus_enabled": "false"}},
    )
    assert upd2.status_code == 200
    u_after, _ = create_invite_and_register(client, admin_hdrs, "bonus_after@test.local")
    assert u_after["user"]["points_balance"] == 0
