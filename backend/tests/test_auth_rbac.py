"""Tests for Area 1: Argon2id, admin bootstrap/CLI, admission gate, cookies/JWT/refresh, rate limiter, RBAC."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.cookies import SimpleCookie
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import create_admin
from app.core import db as core_db
from app.core import ratelimit as ratelimit_mod
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.core.ratelimit import login_rate_limiter
from app.core.security import hash_password_async, verify_password_async
from app.models import AuditLog, EmailWhitelist, InviteCode, User
from app.services.seed import ensure_seed
from tests.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    auth_headers,
    create_invite_and_register,
    login_admin,
    seed_email_otp,
)


def _barrier_post(
    client: TestClient,
    url: str,
    payloads: list[dict],
    headers_list: list[dict[str, str]] | None = None,
) -> list[httpx.Response]:
    n = len(payloads)
    barrier = threading.Barrier(n)

    def _worker(idx: int) -> httpx.Response:
        with httpx.Client(transport=client._transport, base_url=str(client.base_url)) as c:
            barrier.wait(timeout=10)
            hdrs = headers_list[idx] if headers_list else {}
            return c.post(url, json=payloads[idx], headers=hdrs)

    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_worker, i) for i in range(n)]
        return [f.result(timeout=20) for f in futures]


@pytest.mark.anyio
async def test_argon2id_off_loop_hashing_and_verify(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    create_invite_and_register(client, admin_hdrs, "argon@test.local", "StrongPass!99")

    with core_db.SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == "argon@test.local"))
        assert u is not None
        assert u.password_hash.startswith("$argon2id$")

    loop_thread_id = threading.get_ident()
    seen_threads: list[int] = []

    from app.core import security as sec_mod

    orig_hash = sec_mod.hash_password
    orig_verify = sec_mod.verify_password

    def wrapped_hash(pw: str) -> str:
        seen_threads.append(threading.get_ident())
        return orig_hash(pw)

    def wrapped_verify(pw: str, hashed: str) -> bool:
        seen_threads.append(threading.get_ident())
        return orig_verify(pw, hashed)

    sec_mod.hash_password = wrapped_hash
    sec_mod.verify_password = wrapped_verify
    try:
        hashed = await hash_password_async("MySecretPass123!")
        ok = await verify_password_async("MySecretPass123!", hashed)
        bad = await verify_password_async("WrongPass!", hashed)
    finally:
        sec_mod.hash_password = orig_hash
        sec_mod.verify_password = orig_verify

    assert hashed.startswith("$argon2id$")
    assert ok is True
    assert bad is False
    assert len(seen_threads) == 3
    assert all(tid != loop_thread_id for tid in seen_threads)


def test_bootstrap_admin_and_create_admin_cli(client: TestClient) -> None:
    # Startup seed created initial admin idempotently
    with core_db.SessionLocal() as db:
        admins = db.scalars(select(User).where(User.role == "admin")).all()
        assert len(admins) == 1
        assert admins[0].email == ADMIN_EMAIL
        assert admins[0].slot_total == 2
        ensure_seed(db)  # second call is idempotent
        assert db.scalar(select(func.count(User.id)).where(User.role == "admin")) == 1

    # Invalid password rejected with exit code 2
    rc_bad = create_admin.main(["--email", "bad@test.local", "--password", "12345"])
    assert rc_bad == 2
    rc_ctrl = create_admin.main(["--email", "bad@test.local", "--password", "abc\ndef123"])
    assert rc_ctrl == 2

    # Create brand-new admin via CLI
    rc_new = create_admin.main(
        ["--email", "cli_admin@test.local", "--password", "CliStrong123!", "--nickname", "CliAdmin"]
    )
    assert rc_new == 0

    login_cli = client.post(
        "/api/auth/login",
        json={"email": "cli_admin@test.local", "password": "CliStrong123!"},
    )
    assert login_cli.status_code == 200
    assert login_cli.json()["user"]["role"] == "admin"

    # Create normal user, then promote + reset password via CLI -> bumps token_version & writes audit_logs
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "promote@test.local", "OldPass123!")
    uid = user_body["user"]["id"]

    rc_promote = create_admin.main(
        ["--email", "promote@test.local", "--password", "PromotedPass123!"]
    )
    assert rc_promote == 0

    # Old token is invalidated by token_version bump
    me_old = client.get("/api/auth/me", headers=user_hdrs)
    assert me_old.status_code == 401
    assert me_old.json()["code"] == "AUTH_SESSION_REVOKED"

    # Login with promoted password succeeds as admin
    relogin = client.post(
        "/api/auth/login",
        json={"email": "promote@test.local", "password": "PromotedPass123!"},
    )
    assert relogin.status_code == 200
    assert relogin.json()["user"]["role"] == "admin"

    with core_db.SessionLocal() as db:
        u = db.get(User, uid)
        assert u is not None
        assert u.token_version == 2
        cli_audits = db.scalars(
            select(AuditLog).where(
                AuditLog.action.in_(("admin.cli_create", "admin.cli_promote_reset"))
            )
        ).all()
        actions = {a.action for a in cli_audits}
        assert "admin.cli_create" in actions
        assert "admin.cli_promote_reset" in actions


def test_admission_gate_no_open_register_and_invalid_invites(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    # Enable invite_code_required explicitly (new default is false / optional)
    client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"invite_code_required": "true"}},
    )

    # 1. Open registration without invite or whitelist -> 403
    no_adm = client.post(
        "/api/auth/register",
        json={
            "email": "stranger@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp("stranger@test.local"),
            "nickname": "Stranger",
        },
    )
    assert no_adm.status_code == 403
    assert no_adm.json()["code"] == "AUTH_ADMISSION_REQUIRED"

    # 2. Unknown invite code -> 403
    bad_inv = client.post(
        "/api/auth/register",
        json={
            "email": "stranger@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp("stranger@test.local"),
            "invite_code": "NOTEXIST",
        },
    )
    assert bad_inv.status_code == 403
    assert bad_inv.json()["code"] == "AUTH_INVITE_INVALID"

    # 3. Disabled invite code -> 403
    inv_dis = client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": "single", "code": "DISABLED1"},
    ).json()
    with core_db.SessionLocal() as db:
        with atomic_write_tx(db):
            row = db.get(InviteCode, inv_dis["id"])
            assert row is not None
            row.status = "disabled"

    res_dis = client.post(
        "/api/auth/register",
        json={
            "email": "dis@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp("dis@test.local"),
            "invite_code": "DISABLED1",
        },
    )
    assert res_dis.status_code == 403
    assert res_dis.json()["code"] == "AUTH_INVITE_DISABLED"

    # 4. Expired invite code -> 403
    past_iso = utc_iso(utc_now() - timedelta(hours=1))
    client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": "single", "code": "EXPIRED1", "expires_at": past_iso},
    )
    res_exp = client.post(
        "/api/auth/register",
        json={
            "email": "exp@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp("exp@test.local"),
            "invite_code": "EXPIRED1",
        },
    )
    assert res_exp.status_code == 403
    assert res_exp.json()["code"] == "AUTH_INVITE_EXPIRED"


def test_invite_single_limited_permanent_concurrency(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)

    # Single invite (max_uses=1) under 8-thread Barrier race
    single_inv = client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": "single", "code": "SINGLE8"},
    ).json()
    single_payloads = [
        {
            "email": f"s{i}@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp(f"s{i}@test.local"),
            "invite_code": "SINGLE8",
        }
        for i in range(8)
    ]
    single_resps = _barrier_post(client, "/api/auth/register", single_payloads)
    single_codes = [r.status_code for r in single_resps]
    assert single_codes.count(201) == 1
    assert all(c in (201, 403, 409) for c in single_codes)

    with core_db.SessionLocal() as db:
        inv_row = db.get(InviteCode, single_inv["id"])
        assert inv_row is not None
        assert inv_row.used_count == 1
        assert inv_row.status == "exhausted"

    # Limited invite (max_uses=3) under 8-thread Barrier race
    lim_inv = client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": "limited", "max_uses": 3, "code": "LIMIT3"},
    ).json()
    lim_payloads = [
        {
            "email": f"l{i}@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp(f"l{i}@test.local"),
            "invite_code": "LIMIT3",
        }
        for i in range(8)
    ]
    lim_resps = _barrier_post(client, "/api/auth/register", lim_payloads)
    lim_codes = [r.status_code for r in lim_resps]
    assert lim_codes.count(201) == 3
    assert all(c in (201, 403, 409) for c in lim_codes)

    with core_db.SessionLocal() as db:
        inv_row = db.get(InviteCode, lim_inv["id"])
        assert inv_row is not None
        assert inv_row.used_count == 3
        assert inv_row.status == "exhausted"

    # Permanent invite (max_uses=0) allows >3 registrations and remains active
    perm_inv = client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": "permanent", "code": "PERM0"},
    ).json()
    perm_payloads = [
        {
            "email": f"p{i}@test.local",
            "password": "Password123!",
            "verification_code": seed_email_otp(f"p{i}@test.local"),
            "invite_code": "PERM0",
        }
        for i in range(5)
    ]
    perm_resps = _barrier_post(client, "/api/auth/register", perm_payloads)
    assert all(r.status_code == 201 for r in perm_resps)

    with core_db.SessionLocal() as db:
        inv_row = db.get(InviteCode, perm_inv["id"])
        assert inv_row is not None
        assert inv_row.used_count == 5
        assert inv_row.status == "active"


def test_whitelist_atomic_consumption_and_concurrency(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    wl = client.post(
        "/api/admin/whitelist",
        headers=admin_hdrs,
        json={"email": "VIP_Guest@Test.Local", "note": "vip guest"},
    )
    assert wl.status_code == 201
    assert wl.json()["email"] == "vip_guest@test.local"

    shared_otp = seed_email_otp("vip_guest@test.local")
    payloads = [
        {
            "email": "vip_guest@test.local",
            "password": "Password123!",
            "verification_code": shared_otp,
            "nickname": f"W{i}",
        }
        for i in range(6)
    ]
    resps = _barrier_post(client, "/api/auth/register", payloads)
    statuses = [r.status_code for r in resps]
    assert statuses.count(201) == 1
    assert all(c in (201, 400, 409) for c in statuses)

    with core_db.SessionLocal() as db:
        row = db.scalar(select(EmailWhitelist).where(EmailWhitelist.email == "vip_guest@test.local"))
        assert row is not None
        assert row.used is True
        assert row.used_at is not None


def test_normal_user_admin_api_403_unified_error_contract(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "member_only@test.local", nickname="MemberOnly"
    )
    assert user_body["user"]["role"] == "user"

    for path in ("/api/admin/users", "/api/admin/settings", "/api/admin/endpoints", "/api/admin/cards"):
        res = client.get(path, headers=user_hdrs)
        assert res.status_code == 403, f"Expected 403 for {path}, got {res.status_code}"
        body = res.json()
        assert {"code", "message", "detail", "request_id"}.issubset(body.keys())
        assert body["request_id"]


def _parse_set_cookies(headers: httpx.Headers) -> dict[str, dict[str, object]]:
    parsed: dict[str, dict[str, object]] = {}
    for raw in headers.get_list("set-cookie"):
        sc = SimpleCookie()
        sc.load(raw)
        for name, morsel in sc.items():
            parsed[name] = {
                "value": morsel.value,
                "path": morsel["path"],
                "httponly": bool(morsel["httponly"]),
                "samesite": (morsel["samesite"] or "").lower(),
                "max-age": morsel["max-age"],
            }
    return parsed


def test_cookies_flags_bearer_fallback_and_logout(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    create_invite_and_register(client, admin_hdrs, "cookieuser@test.local", "Pass123456!")

    with httpx.Client(transport=client._transport, base_url=str(client.base_url)) as c:
        login_res = c.post(
            "/api/auth/login",
            json={"email": "cookieuser@test.local", "password": "Pass123456!"},
        )
        assert login_res.status_code == 200
        cookies_meta = _parse_set_cookies(login_res.headers)
        assert "td_access" in cookies_meta
        assert "td_refresh" in cookies_meta

        assert cookies_meta["td_access"]["httponly"] is True
        assert cookies_meta["td_access"]["samesite"] == "lax"
        assert cookies_meta["td_access"]["path"] == "/"
        assert cookies_meta["td_access"]["max-age"] == "900"

        assert cookies_meta["td_refresh"]["httponly"] is True
        assert cookies_meta["td_refresh"]["samesite"] == "lax"
        assert cookies_meta["td_refresh"]["path"] == "/api/auth"
        assert cookies_meta["td_refresh"]["max-age"] == "604800"

        # Cookie auth works without Bearer header
        me_cookie = c.get("/api/auth/me")
        assert me_cookie.status_code == 200
        assert me_cookie.json()["email"] == "cookieuser@test.local"

        # Logout clears cookies
        out = c.post("/api/auth/logout")
        assert out.status_code == 200
        cleared_meta = _parse_set_cookies(out.headers)
        assert cleared_meta["td_access"]["max-age"] == "0"
        assert cleared_meta["td_refresh"]["max-age"] == "0"

        # Bearer fallback works without cookies
        token = login_res.json()["access_token"]
        me_bearer = client.get("/api/auth/me", headers=auth_headers(token))
        assert me_bearer.status_code == 200


def test_refresh_multitab_safe_and_session_revocation(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "multitab@test.local", "Pass123456!"
    )
    uid = user_body["user"]["id"]

    # Login with isolated cookie client to capture td_refresh
    with httpx.Client(transport=client._transport, base_url=str(client.base_url)) as tab1:
        r_login = tab1.post(
            "/api/auth/login",
            json={"email": "multitab@test.local", "password": "Pass123456!"},
        )
        assert r_login.status_code == 200
        access_1 = r_login.json()["access_token"]
        refresh_tok = _parse_set_cookies(r_login.headers)["td_refresh"]["value"]

        # Two concurrent tabs calling /api/auth/refresh with same refresh token succeed and preserve token_version
        ref_a = client.post("/api/auth/refresh", json={"refresh_token": str(refresh_tok)})
        ref_b = tab1.post("/api/auth/refresh")
        assert ref_a.status_code == 200
        assert ref_b.status_code == 200

        # Original access token from tab1 still works (no mutual kickout)
        assert client.get("/api/auth/me", headers=auth_headers(access_1)).status_code == 200
        assert (
            client.get("/api/auth/me", headers=auth_headers(ref_a.json()["access_token"])).status_code
            == 200
        )

    # /logout-all increments token_version and invalidates both access & refresh tokens
    out_all = client.post("/api/auth/logout-all", headers=auth_headers(access_1))
    assert out_all.status_code == 200

    revoked_me = client.get("/api/auth/me", headers=auth_headers(access_1))
    assert revoked_me.status_code == 401
    assert revoked_me.json()["code"] == "AUTH_SESSION_REVOKED"

    revoked_ref = client.post("/api/auth/refresh", json={"refresh_token": str(refresh_tok)})
    assert revoked_ref.status_code == 401
    assert revoked_ref.json()["code"] == "AUTH_SESSION_REVOKED"

    # Re-login, then admin /reset-password bumps token_version, invalidates sessions, writes audit_logs
    r_login2 = client.post(
        "/api/auth/login",
        json={"email": "multitab@test.local", "password": "Pass123456!"},
    )
    assert r_login2.status_code == 200
    access_2 = r_login2.json()["access_token"]

    reset_res = client.post(f"/api/admin/users/{uid}/reset-password", headers=admin_hdrs)
    assert reset_res.status_code == 200
    temp_pw = reset_res.json()["temporary_password"]
    assert temp_pw.startswith("Td!")

    assert client.get("/api/auth/me", headers=auth_headers(access_2)).status_code == 401
    # Old password fails, temporary password succeeds
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "multitab@test.local", "password": "Pass123456!"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "multitab@test.local", "password": temp_pw},
        ).status_code
        == 200
    )

    audits = client.get(
        "/api/admin/audit-logs?action=admin.user.reset_password",
        headers=admin_hdrs,
    )
    assert audits.status_code == 200
    assert audits.json()["total"] >= 1
    assert "temporary_password" not in audits.json()["items"][0]["after_summary"]


def test_login_rate_limiter_sliding_window_and_isolation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_hdrs = login_admin(client)
    create_invite_and_register(client, admin_hdrs, "victim@test.local", "CorrectPass123!")
    create_invite_and_register(client, admin_hdrs, "other@test.local", "CorrectPass123!")

    fake_now = [1000.0]
    monkeypatch.setattr(ratelimit_mod, "time", SimpleNamespace(monotonic=lambda: fake_now[0]))
    login_rate_limiter.clear_all()

    ip1_hdrs = {"X-Forwarded-For": "203.0.113.10"}
    ip2_hdrs = {"X-Forwarded-For": "203.0.113.20"}

    # 4 failures inside 5m window -> 401
    for step in range(4):
        fake_now[0] += 10.0
        r = client.post(
            "/api/auth/login",
            headers=ip1_hdrs,
            json={"email": "victim@test.local", "password": f"Wrong{step}"},
        )
        assert r.status_code == 401
        assert r.json()["code"] == "AUTH_INVALID_CREDENTIALS"

    # 5th failure triggers 15m lockout; 6th attempt (even with valid password) returns 429 + Retry-After
    r5 = client.post(
        "/api/auth/login",
        headers=ip1_hdrs,
        json={"email": "victim@test.local", "password": "Wrong5"},
    )
    assert r5.status_code == 401

    r6 = client.post(
        "/api/auth/login",
        headers=ip1_hdrs,
        json={"email": "victim@test.local", "password": "CorrectPass123!"},
    )
    assert r6.status_code == 429
    assert r6.json()["code"] == "AUTH_RATE_LIMITED"
    assert int(r6.headers["Retry-After"]) >= 800

    # Different IP or different email is isolated and unaffected
    other_ip_res = client.post(
        "/api/auth/login",
        headers=ip2_hdrs,
        json={"email": "victim@test.local", "password": "CorrectPass123!"},
    )
    assert other_ip_res.status_code == 200

    other_email_res = client.post(
        "/api/auth/login",
        headers=ip1_hdrs,
        json={"email": "other@test.local", "password": "CorrectPass123!"},
    )
    assert other_email_res.status_code == 200

    # Advance past 15m lockout -> ip1 + victim@test.local can log in again
    fake_now[0] += 905.0
    unlocked = client.post(
        "/api/auth/login",
        headers=ip1_hdrs,
        json={"email": "victim@test.local", "password": "CorrectPass123!"},
    )
    assert unlocked.status_code == 200

    # Verify sliding 5m window expiry & success reset:
    # 3 failures at t=2000, advance +310s (window expired), 4 more failures should NOT lock
    fake_now[0] = 2000.0
    for _ in range(3):
        assert (
            client.post(
                "/api/auth/login",
                headers=ip1_hdrs,
                json={"email": "victim@test.local", "password": "Bad"},
            ).status_code
            == 401
        )
    fake_now[0] += 310.0
    for _ in range(4):
        assert (
            client.post(
                "/api/auth/login",
                headers=ip1_hdrs,
                json={"email": "victim@test.local", "password": "Bad"},
            ).status_code
            == 401
        )
    # 5th attempt with correct password succeeds and resets counter
    ok_res = client.post(
        "/api/auth/login",
        headers=ip1_hdrs,
        json={"email": "victim@test.local", "password": "CorrectPass123!"},
    )
    assert ok_res.status_code == 200


def test_rbac_require_admin_self_guards_and_ban_revocation(client: TestClient) -> None:
    admin_body, admin_hdrs = login_admin(client)
    admin_id = admin_body["user"]["id"]
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "normal@test.local", "Pass123456!")
    user_id = user_body["user"]["id"]

    admin_paths = [
        ("GET", "/api/admin/users"),
        ("GET", "/api/admin/invites"),
        ("GET", "/api/admin/whitelist"),
        ("GET", "/api/admin/cards"),
        ("GET", "/api/admin/products"),
        ("GET", "/api/admin/activities"),
        ("GET", "/api/admin/settings"),
        ("GET", "/api/admin/endpoints"),
        ("GET", "/api/admin/runtime/jobs"),
        ("GET", "/api/admin/audit-logs"),
    ]
    with httpx.Client(transport=client._transport, base_url=str(client.base_url)) as anon_client:
        for method, path in admin_paths:
            unauth = anon_client.request(method, path)
            assert unauth.status_code == 401, f"{path} unauth returned {unauth.status_code}"
            assert unauth.json()["code"] == "AUTH_REQUIRED"

            forbidden = anon_client.request(method, path, headers=user_hdrs)
            assert forbidden.status_code == 403, f"{path} user returned {forbidden.status_code}"
            assert forbidden.json()["code"] == "FORBIDDEN_ADMIN_ONLY"

    # Admin self-ban & self-demote guards
    self_ban = client.patch(
        f"/api/admin/users/{admin_id}",
        headers=admin_hdrs,
        json={"status": "banned"},
    )
    assert self_ban.status_code == 400
    assert self_ban.json()["code"] == "CANNOT_BAN_SELF"

    self_demote = client.patch(
        f"/api/admin/users/{admin_id}",
        headers=admin_hdrs,
        json={"role": "user"},
    )
    assert self_demote.status_code == 400
    assert self_demote.json()["code"] == "CANNOT_DEMOTE_SELF"

    # Banning ordinary user revokes their active session and blocks login
    ban_res = client.patch(
        f"/api/admin/users/{user_id}",
        headers=admin_hdrs,
        json={"status": "banned"},
    )
    assert ban_res.status_code == 200
    assert ban_res.json()["status"] == "banned"

    me_banned = client.get("/api/auth/me", headers=user_hdrs)
    assert me_banned.status_code == 403
    assert me_banned.json()["code"] == "AUTH_USER_DISABLED"

    login_banned = client.post(
        "/api/auth/login",
        json={"email": "normal@test.local", "password": "Pass123456!"},
    )
    assert login_banned.status_code == 403
    assert login_banned.json()["code"] == "AUTH_USER_DISABLED"
