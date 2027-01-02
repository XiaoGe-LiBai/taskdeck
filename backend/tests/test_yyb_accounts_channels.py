"""Tests for seed cleanup, YYB 3-channel QR adaptation, account refresh, and cascade unbind."""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import db as core_db
from app.core.db import atomic_write_tx, utc_iso
from app.models import Project, ServiceEndpoint, User, UserBoundAccount
from app.services import qinglong_async
from tests.conftest import auth_headers, create_invite_and_register, login_admin


def test_seed_contains_no_demo_activities(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    acts = client.get("/api/activities", headers=admin_hdrs)
    assert acts.status_code == 200
    assert acts.json()["items"] == []


@pytest.mark.anyio
async def test_yyb_refresh_and_cascade_unbind_syncs_config_sh(app, monkeypatch) -> None:
    sync_calls: list[tuple[int, str, str]] = []

    async def fake_refresh(endpoint_id, ref, *, client=None):
        return {"nickname": "RefreshedAlice", "avatar": "https://example.com/a.png"}

    async def fake_write_export(endpoint_id, env_name, value, *, comment="", client=None):
        sync_calls.append((endpoint_id, env_name, value))
        return True, f"synced {env_name}"

    monkeypatch.setattr("app.services.yyb_async.refresh_account", fake_refresh)
    monkeypatch.setattr(qinglong_async, "sync_config_sh_exact", fake_write_export)

    with TestClient(app) as tc:
        _, admin_hdrs = login_admin(tc)
        user_body, user_hdrs = create_invite_and_register(
            tc, admin_hdrs, "cascade@test.local", nickname="Cascade"
        )
        uid = user_body["user"]["id"]

        tc.patch(f"/api/admin/users/{uid}", headers=admin_hdrs, json={"slot_total": 2})

        with core_db.SessionLocal() as db, atomic_write_tx(db):
            yyb_ep = ServiceEndpoint(
                kind="yyb",
                name="YYB Container",
                base_url="http://192.168.1.91:8000",
                enabled=True,
                status="active",
                created_at=utc_iso(),
                updated_at=utc_iso(),
            )
            ql_ep = ServiceEndpoint(
                kind="qinglong",
                name="QL Node",
                base_url="http://192.168.1.92:5700",
                enabled=True,
                status="active",
                created_at=utc_iso(),
                updated_at=utc_iso(),
            )
            db.add_all([yyb_ep, ql_ep])
            db.flush()

            acct = UserBoundAccount(
                user_id=uid,
                endpoint_id=yyb_ep.id,
                channel="yyb",
                external_ref="pcmgr:123456",
                nickname="Alice",
                status="expired",
                meta_json='{"login_channel":"pcmgr"}',
                created_at=utc_iso(),
                updated_at=utc_iso(),
            )
            proj = Project(
                project_key="anta:test",
                channel="yyb",
                category="snipe",
                name="Anta Test",
                bind_type="yyb_qr",
                env_name="antacny_wxid",
                endpoint_id=yyb_ep.id,
                ql_endpoint_id=ql_ep.id,
                points_cost=100,
                priority_cost=0,
                status="enabled",
                created_at=utc_iso(),
            )
            db.add_all([acct, proj])
            db.flush()
            u = db.get(User, uid)
            u.slot_used = 1
            u.points_balance = 500
            acct_id = acct.id
            proj_id = proj.id
            ql_id = ql_ep.id

        # Refresh account
        ref_res = tc.post(f"/api/me/accounts/{acct_id}/refresh", headers=user_hdrs)
        assert ref_res.status_code == 200
        ref_json = ref_res.json()
        assert ref_json["account"]["status"] == "active"
        assert ref_json["account"]["nickname"] == "RefreshedAlice"
        assert ref_json["account"]["avatar"] == "https://example.com/a.png"
        assert ref_json["account"]["login_channel"] == "pcmgr"
        assert ref_json["account"]["last_keepalive_ok"] is True

        # Enroll with bound account
        enr = tc.post(
            f"/api/activities/{proj_id}/enroll",
            headers=user_hdrs,
            json={"bound_account_id": acct_id},
        )
        assert enr.status_code == 200
        assert enr.json()["balance"] == 400

        # Check account shows 1 enrolled project
        accts = tc.get("/api/me/accounts", headers=user_hdrs).json()
        assert accts["items"][0]["enrolled_projects_count"] == 1

        # Unbind cascades cancel + refund + slot release + config.sh aggregated sync (empty value)
        unb = tc.delete(f"/api/me/accounts/{acct_id}", headers=user_hdrs)
        assert unb.status_code == 200
        assert unb.json()["cancelled_enrollments"] == 1
        assert (ql_id, "antacny_wxid", "") in sync_calls

        me = tc.get("/api/auth/me", headers=user_hdrs).json()
        assert me["slot_used"] == 0
        assert me["points_balance"] == 500


@pytest.mark.anyio
async def test_yyb_scan_settings_global_switch_and_restore(app) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    state = {"channel": "appstore"}

    async def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        body = _json.loads(request.content.decode()) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/api/scan-settings" and request.method == "GET":
            return httpx.Response(200, json={"code": 0, "data": {"channel": state["channel"], "scope": "global"}})
        if request.url.path == "/api/scan-settings" and request.method == "PUT":
            state["channel"] = body["channel"]
            return httpx.Response(200, json={"code": 0, "data": {"channel": state["channel"], "scope": "global"}})
        if request.url.path == "/qr" and request.method == "POST":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"session_id": "up-1", "expires_in": 120, "product": state["channel"]}},
            )
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    async with app.router.lifespan_context(app):
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            admin_login = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            admin_hdrs = auth_headers(admin_login.json()["access_token"])
            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=admin_hdrs,
                    json={
                        "kind": "yyb",
                        "name": "YYB Web Scan",
                        "base_url": "http://192.168.1.93:8000",
                        "integration_token": "tok",
                    },
                )
            ).json()

            res = await ac.post(
                "/api/activities/yyb-qr/start",
                headers=admin_hdrs,
                json={"endpoint_id": ep["id"], "scan_channel": "pcmgr"},
            )
            assert res.status_code == 201
            data = res.json()
            assert data["scan_channel"] == "pcmgr"
            assert data["effective_channel"] == "pcmgr"
            # Global setting restored back to original 'appstore'
            assert state["channel"] == "appstore"
            assert [c[1] for c in calls] == [
                "/api/scan-settings",
                "/api/scan-settings",
                "/qr",
                "/api/scan-settings",
            ]
        await app.state.http_client.aclose()


@pytest.mark.anyio
async def test_admin_sync_yyb_accounts_rbac_idempotency_and_offline_mark(app, monkeypatch) -> None:
    dataset = [
        {
            "id": 2,
            "openid": "pcmgr:624663846",
            "nickname": "春茶与暮影",
            "remark": None,
            "scan_product": "pcmgr",
            "status": "alive",
            "last_checked_at": 1798117207,
        },
        {
            "id": 6,
            "openid": "pcmgr:385344680",
            "nickname": "\u3000\u3000\xa0",
            "remark": "大号",
            "scan_product": "pcmgr",
            "status": "alive",
            "last_checked_at": 1798117205,
        },
    ]

    async def fake_list(endpoint_id=None, *, client=None):
        return list(dataset)

    monkeypatch.setattr("app.services.yyb_async.list_accounts", fake_list)

    with TestClient(app) as tc:
        _, admin_hdrs = login_admin(tc)
        _, user_hdrs = create_invite_and_register(
            tc, admin_hdrs, "friend_sync@test.local", nickname="Friend"
        )

        # Non-admin denied
        denied = tc.post("/api/me/accounts/sync-yyb", headers=user_hdrs)
        assert denied.status_code == 403

        # Admin gets enough slots and creates YYB endpoint
        with core_db.SessionLocal() as db, atomic_write_tx(db):
            ep = ServiceEndpoint(
                kind="yyb",
                name="YYB Live",
                base_url="http://192.168.1.94:8000",
                enabled=True,
                status="active",
                created_at=utc_iso(),
                updated_at=utc_iso(),
            )
            db.add(ep)
            db.flush()
            ep_id = ep.id

        # Default sync does NOT auto-import unbound accounts into admin's account
        r0 = tc.post(f"/api/me/accounts/sync-yyb?endpoint_id={ep_id}", headers=admin_hdrs)
        assert r0.status_code == 200
        assert r0.json()["imported"] == 0
        assert r0.json()["skipped"] == 2
        assert tc.get("/api/me/accounts", headers=admin_hdrs).json()["slot_used"] == 0

        # Explicit import_unbound=true imports 2 accounts
        r1 = tc.post(
            f"/api/me/accounts/sync-yyb?endpoint_id={ep_id}&import_unbound=true",
            headers=admin_hdrs,
        )
        assert r1.status_code == 200
        assert r1.json()["imported"] == 2
        assert r1.json()["updated"] == 0

        accts = tc.get("/api/me/accounts", headers=admin_hdrs).json()
        assert accts["slot_used"] == 2
        refs = {a["external_ref"]: a for a in accts["items"]}
        assert refs["pcmgr:624663846"]["login_channel"] == "pcmgr"
        assert refs["pcmgr:385344680"]["nickname"] == "大号"

        # Second sync is idempotent (no duplicate rows, no extra slot)
        r2 = tc.post(f"/api/me/accounts/sync-yyb?endpoint_id={ep_id}", headers=admin_hdrs)
        assert r2.status_code == 200
        assert r2.json()["imported"] == 0
        assert r2.json()["updated"] == 2
        assert tc.get("/api/me/accounts", headers=admin_hdrs).json()["slot_used"] == 2

        # Missing upstream account marked expired, NOT deleted
        dataset.pop()
        r3 = tc.post(f"/api/me/accounts/sync-yyb?endpoint_id={ep_id}", headers=admin_hdrs)
        assert r3.status_code == 200
        assert r3.json()["marked_offline"] == 1
        accts3 = tc.get("/api/me/accounts", headers=admin_hdrs).json()
        assert len(accts3["items"]) == 2
        refs3 = {a["external_ref"]: a for a in accts3["items"]}
        assert refs3["pcmgr:385344680"]["status"] == "expired"

