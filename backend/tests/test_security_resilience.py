"""Tests for Area 3: HKDF dual subkeys, InvalidToken degraded, clear_fields, SSRF, redirects, health, errors, settings."""
from __future__ import annotations

import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import db as core_db
from app.core.config import get_settings
from app.core.crypto import (
    decrypt_secret,
    encrypt_secret,
    get_card_hmac_key,
    get_endpoint_fernet,
    hash_card_code,
    verify_card_code,
)
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.models import AuditLog, ServiceEndpoint
from app.services import qinglong_async, yyb_async
from tests.conftest import login_admin


def test_hkdf_dual_subkeys_isolation_and_card_hmac() -> None:
    secret_a = "master-secret-alpha-32bytes-0001"
    secret_b = "master-secret-beta--32bytes-0002"

    f_a = get_endpoint_fernet(secret_a)
    hmac_a = get_card_hmac_key(secret_a)
    assert len(hmac_a) == 32

    # Fernet key and card HMAC subkey must be distinct (HKDF domain separation)
    token = f_a.encrypt(b"secret-payload")
    assert f_a.decrypt(token) == b"secret-payload"
    assert hmac_a not in token

    # Card HMAC normalization & constant-time verify
    digest_1 = hash_card_code("  td-ab12-cd34 ", secret_key=secret_a)
    digest_2 = hash_card_code("TD-AB12-CD34", secret_key=secret_a)
    assert digest_1 == digest_2
    assert verify_card_code("td-ab12-cd34", digest_1, secret_key=secret_a) is True
    assert verify_card_code("td-ab12-cd34", digest_1, secret_key=secret_b) is False

    # Rotating key causes graceful InvalidToken -> degraded=True without raising
    enc = encrypt_secret("my-client-secret", secret_key=secret_a)
    ok_res = decrypt_secret(enc, secret_key=secret_a)
    assert ok_res.degraded is False
    assert ok_res.value == "my-client-secret"

    bad_res = decrypt_secret(enc, secret_key=secret_b)
    assert bad_res.degraded is True
    assert bad_res.value is None


def test_endpoint_key_rotation_degraded_recovery_and_clear_fields(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_hdrs = login_admin(client)

    # Create QingLong and YYB endpoints under secret A
    ql = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "qinglong",
            "name": "QL Node 1",
            "base_url": "http://192.168.1.50:5700",
            "client_id": "cid-123456",
            "client_secret": "csec-abcdef",
            "username": "qladmin",
            "password": "qlpassword",
        },
    )
    assert ql.status_code == 201
    ql_data = ql.json()
    ql_id = ql_data["id"]
    assert ql_data["lan_warning"] is True
    assert ql_data["status"] == "standby"
    assert ql_data["has_client_id"] is True
    assert ql_data["client_id_mask"] == "ci****56"
    assert ql_data["has_client_secret"] is True
    assert ql_data["client_secret_mask"] == "cs****ef"

    yyb = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "yyb",
            "name": "YYB Node 1",
            "base_url": "http://127.0.0.1:8888",
            "integration_token": "yyb-tok-9999",
        },
    )
    assert yyb.status_code == 201
    yyb_id = yyb.json()["id"]

    # Blank or omitted secret fields MUST preserve existing encrypted values
    keep_patch = client.patch(
        f"/api/admin/endpoints/{ql_id}",
        headers=admin_hdrs,
        json={"name": "QL Node Renamed", "client_secret": "", "client_id": None},
    )
    assert keep_patch.status_code == 200
    assert keep_patch.json()["name"] == "QL Node Renamed"
    assert keep_patch.json()["has_client_secret"] is True
    assert keep_patch.json()["client_secret_mask"] == "cs****ef"
    assert keep_patch.json()["has_client_id"] is True
    assert keep_patch.json()["client_id_mask"] == "ci****56"

    # Invalid clear_fields -> 422 VALIDATION_ERROR
    bad_clear = client.patch(
        f"/api/admin/endpoints/{ql_id}",
        headers=admin_hdrs,
        json={"clear_fields": ["nonexistent_secret"]},
    )
    assert bad_clear.status_code == 422
    assert bad_clear.json()["code"] == "VALIDATION_ERROR"

    # Explicit clear_fields (including *_enc normalization) wipes only targeted fields
    wipe = client.patch(
        f"/api/admin/endpoints/{ql_id}",
        headers=admin_hdrs,
        json={"clear_fields": ["password_enc", "username"]},
    )
    assert wipe.status_code == 200
    assert wipe.json()["has_password"] is False
    assert wipe.json()["password_mask"] == ""
    assert wipe.json()["has_username"] is False
    assert wipe.json()["username_mask"] == ""
    assert wipe.json()["has_client_secret"] is True

    # Rotate TASKDECK_SECRET_KEY -> old JWT fails 401; re-login admin under new key -> GET/check return 200 with degraded & [KEY_MISMATCH]
    old_admin_hdrs = dict(admin_hdrs)
    monkeypatch.setenv("TASKDECK_SECRET_KEY", "rotated-new-master-secret-32bytes-xyz")
    get_settings.cache_clear()

    old_jwt_res = client.get("/api/admin/endpoints", headers=old_admin_hdrs)
    assert old_jwt_res.status_code == 401
    assert old_jwt_res.json()["code"] == "AUTH_TOKEN_INVALID"

    _, admin_hdrs = login_admin(client)
    listed = client.get("/api/admin/endpoints", headers=admin_hdrs)
    assert listed.status_code == 200
    ql_item = next(e for e in listed.json()["items"] if e["id"] == ql_id)
    yyb_item = next(e for e in listed.json()["items"] if e["id"] == yyb_id)
    assert ql_item["status"] == "degraded"
    assert ql_item["client_id_mask"] == "[KEY_MISMATCH]"
    assert ql_item["client_secret_mask"] == "[KEY_MISMATCH]"
    assert ql_item["has_client_id"] is True
    assert yyb_item["status"] == "degraded"
    assert yyb_item["integration_token_mask"] == "[KEY_MISMATCH]"

    detail = client.get(f"/api/admin/endpoints/{ql_id}", headers=admin_hdrs)
    assert detail.status_code == 200
    assert detail.json()["status"] == "degraded"

    chk = client.post(f"/api/admin/endpoints/{ql_id}/check", headers=admin_hdrs)
    assert chk.status_code == 200
    assert chk.json()["ok"] is False
    assert chk.json()["endpoint"]["status"] == "degraded"
    assert chk.json()["message"] == "密钥变更，请重新录入凭据"
    assert chk.json()["endpoint"]["last_message"] == "密钥变更，请重新录入凭据"

    # Re-entering secrets under new key resets status back to standby
    reenter = client.patch(
        f"/api/admin/endpoints/{ql_id}",
        headers=admin_hdrs,
        json={"client_id": "new-cid-11", "client_secret": "new-csec-22"},
    )
    assert reenter.status_code == 200
    assert reenter.json()["status"] == "standby"
    assert reenter.json()["client_id_mask"] == "ne****11"
    assert reenter.json()["client_secret_mask"] == "ne****22"


def test_ssrf_guard_lan_public_and_blocked_targets(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_hdrs = login_admin(client)

    # RFC1918, loopback, and .local -> allowed with lan_warning=True
    for lan_url in (
        "http://192.168.1.10:5700",
        "http://10.0.0.5:8080",
        "http://172.16.0.2:8100",
        "http://127.0.0.1:5700",
        "http://qinglong.local:5700",
    ):
        res = validate_endpoint_url(lan_url, resolve_dns=False)
        assert res.lan_warning is True

    # Public IP -> lan_warning=False
    pub = validate_endpoint_url("https://8.8.8.8:8443/api", resolve_dns=False)
    assert pub.lan_warning is False

    # Blocked cloud metadata, link-local, unspecified, embedded IPv4, non-http(s), control chars
    blocked_urls = [
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.170.2/v2/credentials",
        "http://100.100.100.200/latest/meta-data/",
        "http://[fd00:ec2::254]/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[::ffff:169.254.169.254]/",
        "http://[fe80::1]/",
        "http://0.0.0.0:8080/",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http://192.168.1.10:5700/\nheader",
    ]
    for bad_url in blocked_urls:
        with pytest.raises(AppError) as exc_info:
            validate_endpoint_url(bad_url, resolve_dns=False)
        assert exc_info.value.status_code == 400
        assert exc_info.value.code in ("SSRF_BLOCKED", "SSRF_INVALID_SCHEME", "SSRF_INVALID_HOST")

        # Also rejected via POST /api/admin/endpoints
        api_res = client.post(
            "/api/admin/endpoints",
            headers=admin_hdrs,
            json={"kind": "qinglong", "name": "Bad", "base_url": bad_url},
        )
        assert api_res.status_code == 400

    # DNS resolution returning blocked IP (169.254.169.254) -> SSRF_BLOCKED
    monkeypatch.setattr(
        "app.core.ssrf.socket.getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))
        ],
    )
    dns_res = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={"kind": "yyb", "name": "Evil DNS", "base_url": "https://evil.example.com"},
    )
    assert dns_res.status_code == 400
    assert dns_res.json()["code"] == "SSRF_BLOCKED"


@pytest.mark.anyio
async def test_upstream_http_302_redirect_blocked_ql_and_yyb(app) -> None:
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            login_res = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            hdrs = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

            ql_ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=hdrs,
                    json={
                        "kind": "qinglong",
                        "name": "QL Redirect",
                        "base_url": "http://192.168.1.99:5700",
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                )
            ).json()
            yyb_ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=hdrs,
                    json={
                        "kind": "yyb",
                        "name": "YYB Redirect",
                        "base_url": "http://192.168.1.99:8080",
                        "integration_token": "tok",
                    },
                )
            ).json()

            def redirect_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    302,
                    headers={"Location": "http://169.254.169.254/latest/meta-data/"},
                )

            orig_client = app.state.http_client
            mock_client = httpx.AsyncClient(
                transport=httpx.MockTransport(redirect_handler),
                follow_redirects=False,
            )
            app.state.http_client = mock_client
            try:
                with pytest.raises(qinglong_async.QingLongError) as ql_exc:
                    await qinglong_async.list_envs(ql_ep["id"], client=app.state.http_client)
                assert ql_exc.value.code == "QL_REDIRECT_BLOCKED"

                with pytest.raises(yyb_async.YybError) as yyb_exc:
                    await yyb_async.list_accounts(yyb_ep["id"], client=app.state.http_client)
                assert yyb_exc.value.code == "YYB_REDIRECT_BLOCKED"

                # Endpoint check marks endpoint degraded instead of following redirect
                chk_ql = await ac.post(
                    f"/api/admin/endpoints/{ql_ep['id']}/check",
                    headers=hdrs,
                )
                assert chk_ql.status_code == 200
                assert chk_ql.json()["ok"] is False
                assert chk_ql.json()["endpoint"]["status"] == "degraded"

                chk_yyb = await ac.post(
                    f"/api/admin/endpoints/{yyb_ep['id']}/check",
                    headers=hdrs,
                )
                assert chk_yyb.status_code == 200
                assert chk_yyb.json()["ok"] is False
                assert chk_yyb.json()["endpoint"]["status"] == "degraded"
            finally:
                app.state.http_client = orig_client
                await mock_client.aclose()


def test_health_and_site_info_with_degraded_standby_disabled_endpoints(
    client: TestClient,
) -> None:
    _, admin_hdrs = login_admin(client)

    # Standby default
    h1 = client.get("/api/health")
    assert h1.status_code == 200
    assert h1.json()["status"] == "ok"
    assert h1.json()["database"] == "sqlite-wal"
    s1 = client.get("/api/site-info")
    assert s1.status_code == 200
    assert s1.json()["integrations"] == {
        "qinglong": "STANDBY",
        "daidai": "STANDBY",
        "yyb": "STANDBY",
    }

    # Create disabled QL and degraded YYB endpoints -> /api/health STILL 200
    ep_ql = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "qinglong",
            "name": "QL Disabled",
            "base_url": "http://192.168.1.51:5700",
            "enabled": False,
        },
    ).json()
    ep_yyb = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "yyb",
            "name": "YYB Degraded",
            "base_url": "http://192.168.1.52:8080",
            "enabled": True,
        },
    ).json()
    with core_db.SessionLocal() as db:
        from app.core.db import atomic_write_tx

        with atomic_write_tx(db):
            row = db.get(ServiceEndpoint, ep_yyb["id"])
            assert row is not None
            row.status = "degraded"

    h2 = client.get("/api/health")
    assert h2.status_code == 200
    assert h2.json()["status"] == "ok"

    s2 = client.get("/api/site-info")
    assert s2.status_code == 200
    assert s2.json()["integrations"] == {
        "qinglong": "DISABLED",
        "daidai": "STANDBY",
        "yyb": "DEGRADED",
    }
    assert ep_ql["status"] == "disabled"


def test_unified_error_contract_request_id_and_security_headers(app) -> None:
    @app.get("/api/_test_boom")
    def _boom():
        raise RuntimeError("sensitive internal detail")

    # Ensure test route precedes SPA catch-all route when frontend/dist exists
    boom_route = app.router.routes.pop()
    app.router.routes.insert(0, boom_route)

    expected_sec_headers = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "strict-origin-when-cross-origin",
    }

    with TestClient(app, raise_server_exceptions=False) as client:
        # 1. 200 response with valid echoed X-Request-ID + security headers
        r200 = client.get("/api/health", headers={"X-Request-ID": "req-custom_01.ok"})
        assert r200.status_code == 200
        assert r200.headers["X-Request-ID"] == "req-custom_01.ok"
        for hk, hv in expected_sec_headers.items():
            assert r200.headers[hk] == hv
        assert "default-src 'self'" in r200.headers["content-security-policy"]

        # 2. Invalid X-Request-ID replaced with safe generated hex ID
        r_bad_rid = client.get("/api/health", headers={"X-Request-ID": "bad id with spaces!!"})
        assert r_bad_rid.status_code == 200
        assert r_bad_rid.headers["X-Request-ID"] != "bad id with spaces!!"
        assert len(r_bad_rid.headers["X-Request-ID"]) == 32

        # 3. AppError (401)
        r401 = client.get("/api/auth/me", headers={"X-Request-ID": "trace-401"})
        assert r401.status_code == 401
        b401 = r401.json()
        assert set(b401.keys()) == {"code", "message", "detail", "request_id"}
        assert b401["code"] == "AUTH_REQUIRED"
        assert b401["request_id"] == "trace-401"
        assert r401.headers["X-Request-ID"] == "trace-401"
        for hk, hv in expected_sec_headers.items():
            assert r401.headers[hk] == hv

        # 4. StarletteHTTPException (404)
        r404 = client.get("/api/definitely-nonexistent-route", headers={"X-Request-ID": "trace-404"})
        assert r404.status_code == 404
        b404 = r404.json()
        assert set(b404.keys()) == {"code", "message", "detail", "request_id"}
        assert b404["code"] == "HTTP_404"
        assert b404["request_id"] == "trace-404"
        for hk, hv in expected_sec_headers.items():
            assert r404.headers[hk] == hv

        # 5. RequestValidationError (422)
        r422 = client.post(
            "/api/auth/login",
            headers={"X-Request-ID": "trace-422"},
            json={"email": "not-an-email", "password": ""},
        )
        assert r422.status_code == 422
        b422 = r422.json()
        assert set(b422.keys()) == {"code", "message", "detail", "request_id"}
        assert b422["code"] == "VALIDATION_ERROR"
        assert b422["request_id"] == "trace-422"
        for hk, hv in expected_sec_headers.items():
            assert r422.headers[hk] == hv

        # 6. Unhandled Exception (500, detail=None when debug=False)
        r500 = client.get("/api/_test_boom", headers={"X-Request-ID": "trace-500"})
        assert r500.status_code == 500
        b500 = r500.json()
        assert set(b500.keys()) == {"code", "message", "detail", "request_id"}
        assert b500["code"] == "INTERNAL_ERROR"
        assert b500["detail"] is None
        assert b500["request_id"] == "trace-500"
        for hk, hv in expected_sec_headers.items():
            assert r500.headers[hk] == hv


def test_admin_settings_bool_rejection_range_validation_and_audit(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)

    # Boolean values in settings dict or list items must be rejected (422 VALIDATION_ERROR)
    for bad_payload in (
        {"settings": {"checkin_base_reward": True}},
        {"settings": {"vip1_signin_mult": False}},
        {"settings": {"checkin_surprise_pool": [0, True, 50]}},
    ):
        res = client.put("/api/admin/settings", headers=admin_hdrs, json=bad_payload)
        assert res.status_code == 422
        assert res.json()["code"] == "VALIDATION_ERROR"

    # Out-of-range values rejected with 400 INVALID_SETTING
    for bad_range in (
        {"settings": {"vip1_pay_bps": 50}},
        {"settings": {"vip1_pay_bps": 10001}},
        {"settings": {"vip1_signin_mult": 0.5}},
        {"settings": {"vip2_signin_mult": 11.0}},
        {"settings": {"checkin_streak_bonuses": [-10, 50]}},
        {"settings": {"checkin_surprise_pool": []}},
        {"settings": {"vip1_days": 0}},
    ):
        res = client.put("/api/admin/settings", headers=admin_hdrs, json=bad_range)
        assert res.status_code == 400
        assert res.json()["code"] == "INVALID_SETTING"

    # Valid update persists and writes audit_logs
    ok_res = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"checkin_base_reward": 120, "vip1_pay_bps": 9200}},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["economy"]["checkin_base_reward"] == 120
    assert ok_res.json()["economy"]["vip1_pay_bps"] == 9200

    with core_db.SessionLocal() as db:
        from sqlalchemy import select

        audits = db.scalars(
            select(AuditLog).where(AuditLog.action == "admin.settings.update")
        ).all()
        assert len(audits) >= 1
