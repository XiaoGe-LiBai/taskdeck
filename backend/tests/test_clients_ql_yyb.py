"""Tests for Area 4 (Part 1): QingLong & YYB async clients, local ThreadingHTTPServer check, and YYB QR flow."""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.core import db as core_db
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.models import ProjectEnrollment, QrSession, User, UserBoundAccount
from app.services import qinglong_async, qrcode_svc, yyb_async
from tests.conftest import auth_headers


def _start_local_stub_server() -> tuple[ThreadingHTTPServer, int, dict[str, int]]:
    lock = threading.Lock()
    hits = {"ql_token": 0, "ql_crons": 0, "ql_envs": 0, "yyb_accounts": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # pragma: no cover
            return

        def _send_json(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/open/auth/token":
                with lock:
                    hits["ql_token"] += 1
                self._send_json(200, {"code": 200, "data": {"token": "stub-ql-jwt", "expiration": 9999999999}})
                return
            if parsed.path == "/open/crons":
                if self.headers.get("Authorization") != "Bearer stub-ql-jwt":
                    self._send_json(401, {"code": 401, "message": "unauthorized"})
                    return
                with lock:
                    hits["ql_crons"] += 1
                self._send_json(200, {"code": 200, "data": {"data": [{"id": 1, "name": "cron1"}], "total": 1}})
                return
            if parsed.path == "/open/envs":
                with lock:
                    hits["ql_envs"] += 1
                self._send_json(200, {"code": 200, "data": [{"id": 10, "name": "TK", "value": "v1"}]})
                return
            if parsed.path == "/accounts":
                if self.headers.get("Authorization") != "Bearer stub-yyb-tok":
                    self._send_json(401, {"code": 401, "message": "unauthorized"})
                    return
                with lock:
                    hits["yyb_accounts"] += 1
                self._send_json(200, {"code": 0, "data": [{"id": "acc1", "nickname": "StubYYB"}]})
                return
            if parsed.path in ("/api/qinglong/status", "/api/version"):
                self._send_json(200, {"code": 0, "data": {"ok": True, "version": "2.0-stub"}})
                return
            self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, hits


@pytest.mark.anyio
async def test_local_http_server_endpoint_create_and_check_ql_and_yyb(app) -> None:
    server, port, hits = _start_local_stub_server()
    try:
        base_url = f"http://127.0.0.1:{port}"
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as ac:
                login_res = await ac.post(
                    "/api/auth/login",
                    json={"email": "admin@test.local", "password": "AdminPass123!"},
                )
                hdrs = auth_headers(login_res.json()["access_token"])

                ql_ep = (
                    await ac.post(
                        "/api/admin/endpoints",
                        headers=hdrs,
                        json={
                            "kind": "qinglong",
                            "name": "Local Stub QL",
                            "base_url": base_url,
                            "client_id": "cid",
                            "client_secret": "csec",
                        },
                    )
                ).json()
                assert ql_ep["lan_warning"] is True
                assert ql_ep["status"] == "standby"

                chk_ql = await ac.post(f"/api/admin/endpoints/{ql_ep['id']}/check", headers=hdrs)
                assert chk_ql.status_code == 200
                assert chk_ql.json()["ok"] is True
                assert chk_ql.json()["endpoint"]["status"] == "active"

                yyb_ep = (
                    await ac.post(
                        "/api/admin/endpoints",
                        headers=hdrs,
                        json={
                            "kind": "yyb",
                            "name": "Local Stub YYB",
                            "base_url": base_url,
                            "integration_token": "stub-yyb-tok",
                        },
                    )
                ).json()
                chk_yyb = await ac.post(f"/api/admin/endpoints/{yyb_ep['id']}/check", headers=hdrs)
                assert chk_yyb.status_code == 200
                assert chk_yyb.json()["ok"] is True
                assert chk_yyb.json()["endpoint"]["status"] == "active"

                site = await ac.get("/api/site-info")
                assert site.status_code == 200
                assert site.json()["integrations"] == {
                    "qinglong": "ACTIVE",
                    "daidai": "STANDBY",
                    "yyb": "ACTIVE",
                }

                assert hits["ql_token"] == 1
                assert hits["ql_crons"] >= 1
                assert hits["ql_envs"] >= 1
                assert hits["yyb_accounts"] >= 1
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.anyio
async def test_qinglong_token_cache_401_retry_envs_crons_and_web_log_traversal(app) -> None:
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            login_res = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            hdrs = auth_headers(login_res.json()["access_token"])
            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=hdrs,
                    json={
                        "kind": "qinglong",
                        "name": "Mock QL",
                        "base_url": "http://192.168.1.80:5700",
                        "client_id": "cid-ql",
                        "client_secret": "csec-ql",
                        "username": "qluser",
                        "password": "qlpassword",
                    },
                )
            ).json()
            ep_id = ep["id"]

        state = {
            "token_calls": 0,
            "current_token": "tok-1",
            "envs_mode": "list",
            "put_calls": [],
            "web_login_calls": 0,
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            qs = parse_qs(request.url.query.decode())

            if path == "/open/auth/token":
                await asyncio.sleep(0.02)
                state["token_calls"] += 1
                tok = f"tok-{state['token_calls']}"
                state["current_token"] = tok
                return httpx.Response(200, json={"code": 200, "data": {"token": tok, "expiration": 9999999999}})

            if path == "/open/envs" and request.method == "GET":
                auth = request.headers.get("Authorization", "")
                if auth != f"Bearer {state['current_token']}" or (
                    state["token_calls"] == 1 and state.get("force_expire_once")
                ):
                    state["force_expire_once"] = False
                    return httpx.Response(401, json={"code": 401, "message": "jwt expired"})
                if state["envs_mode"] == "list":
                    return httpx.Response(200, json={"code": 200, "data": [{"id": 1, "name": "A", "value": "1"}]})
                return httpx.Response(
                    200,
                    json={"code": 200, "data": {"data": [{"id": 2, "name": "B", "value": "2"}]}},
                )

            if path == "/open/envs/99" and request.method == "GET":
                return httpx.Response(200, json={"code": 200, "data": {"id": 99, "name": "SINGLE", "value": "99"}})

            if path == "/open/envs" and request.method == "POST":
                body = json.loads(request.content)
                return httpx.Response(200, json={"code": 200, "data": body})

            if path == "/open/envs" and request.method == "PUT":
                body = json.loads(request.content)
                state["put_calls"].append(body)
                if isinstance(body, list):
                    # Reject list format to test automatic dict fallback
                    return httpx.Response(400, json={"code": 400, "message": "expect object"})
                return httpx.Response(200, json={"code": 200, "data": body})

            if path == "/open/crons" and request.method == "GET":
                page = int(qs.get("page", ["1"])[0])
                if page == 1:
                    return httpx.Response(
                        200,
                        json={"code": 200, "data": {"data": [{"id": 1}, {"id": 2}], "total": 3}},
                    )
                return httpx.Response(200, json={"code": 200, "data": {"data": [{"id": 3}], "total": 3}})

            if path == "/api/user/login" and request.method == "POST":
                state["web_login_calls"] += 1
                return httpx.Response(200, json={"code": 200, "data": {"token": "web-jwt-1"}})

            if path == "/api/logs" and request.method == "GET":
                assert request.headers.get("Authorization") == "Bearer web-jwt-1"
                return httpx.Response(200, json={"code": 200, "data": [{"name": "task.log"}]})

            if path.startswith("/api/logs/") and request.method == "GET":
                assert request.headers.get("Authorization") == "Bearer web-jwt-1"
                return httpx.Response(200, json={"code": 200, "data": "log line 1\nlog line 2"})

            return httpx.Response(404, json={"message": "unhandled"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            # 1. Concurrent list_envs share per-endpoint asyncio.Lock -> only 1 token fetch
            res_a, res_b = await asyncio.gather(
                qinglong_async.list_envs(ep_id, client=mock_client),
                qinglong_async.list_envs(ep_id, client=mock_client),
            )
            assert state["token_calls"] == 1
            assert res_a[0]["name"] == "A"
            assert res_b[0]["name"] == "A"

            # 2. Dict {"data": [...]} & single env_id
            state["envs_mode"] = "dict"
            envs_dict = await qinglong_async.list_envs(ep_id, client=mock_client)
            assert envs_dict[0]["name"] == "B"
            env_single = await qinglong_async.list_envs(ep_id, env_id=99, client=mock_client)
            assert env_single[0]["id"] == 99

            # 3. 401/jwt-expired triggers single refresh retry
            state["force_expire_once"] = True
            refreshed = await qinglong_async.list_envs(ep_id, client=mock_client)
            assert state["token_calls"] == 2
            assert refreshed[0]["name"] == "B"

            # 4. save_env strips \r\n -> \n and falls back PUT list -> PUT dict
            saved = await qinglong_async.save_env(
                ep_id,
                "MY_CK",
                "line1\r\nline2\rline3  ",
                remarks="rmk",
                env_id=12,
                client=mock_client,
            )
            assert len(state["put_calls"]) == 2
            assert isinstance(state["put_calls"][0], list)
            assert isinstance(state["put_calls"][1], dict)
            assert saved["value"] == "line1\nline2\nline3"

            # 5. Paginated list_crons combines page 1 and page 2
            crons = await qinglong_async.list_crons(ep_id, page_size=2, client=mock_client)
            assert [c["id"] for c in crons] == [1, 2, 3]

            # 6. Web API list_logs + get_log_content + path traversal blocking
            logs = await qinglong_async.list_logs(ep_id, client=mock_client)
            assert logs[0]["name"] == "task.log"
            content = await qinglong_async.get_log_content(ep_id, "jobs/daily.log", client=mock_client)
            assert "log line 1" in content
            assert state["web_login_calls"] == 1

            for bad_path in (
                "../etc/passwd",
                "dir\\file.log",
                "/etc/passwd",
                "%2e%2e/secret",
                "ok\x00.log",
                "",
            ):
                with pytest.raises(qinglong_async.QingLongError) as exc_info:
                    await qinglong_async.get_log_content(ep_id, bad_path, client=mock_client)
                assert exc_info.value.code == "QL_INVALID_LOG_PATH"


@pytest.mark.anyio
async def test_yyb_bearer_503_cookie_fallback_get_code_and_account_ref(app) -> None:
    # extract_account_ref accepts id/uin/openid, rejects wxid-only
    assert yyb_async.extract_account_ref({"id": 123, "wxid": "wx_1"}) == "123"
    assert yyb_async.extract_account_ref({"uin": "u999"}) == "u999"
    assert yyb_async.extract_account_ref({"openid": "op_abc"}) == "op_abc"
    with pytest.raises(yyb_async.YybError) as exc_ref:
        yyb_async.extract_account_ref({"wxid": "wx_only", "nickname": "NoId"})
    assert exc_ref.value.code == "YYB_INVALID_ACCOUNT"

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            login_res = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            hdrs = auth_headers(login_res.json()["access_token"])
            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=hdrs,
                    json={
                        "kind": "yyb",
                        "name": "Mock YYB Fallback",
                        "base_url": "http://192.168.1.81:8080",
                        "integration_token": "bearer-tok",
                        "username": "yybuser",
                        "password": "yybpassword",
                    },
                )
            ).json()
            ep_id = ep["id"]

        seen: list[tuple[str, str, str | None]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            seen.append((request.method, path, request.headers.get("Authorization")))
            if path == "/accounts":
                if request.headers.get("Authorization") == "Bearer bearer-tok":
                    return httpx.Response(503, json={"code": 503, "message": "integration api is disabled"})
                # Cookie fallback succeeded
                assert "yyb_sid=cookie-ok" in request.headers.get("Cookie", "")
                return httpx.Response(200, json={"code": 0, "data": [{"id": "yyb-100", "nickname": "FallbackAcc"}]})
            if path == "/login":
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"ok": True}},
                    headers={"Set-Cookie": "yyb_sid=cookie-ok; Path=/; HttpOnly"},
                )
            if path == "/integration/actions/get-code":
                return httpx.Response(503, json={"code": 503, "message": "integration api is disabled"})
            if path == "/wxapp/getCode":
                assert "yyb_sid=cookie-ok" in request.headers.get("Cookie", "")
                return httpx.Response(200, json={"code": 0, "data": {"code": "WX_CODE_777"}})
            return httpx.Response(404, json={"error": "not found"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            accts = await yyb_async.list_accounts(ep_id, client=mock_client)
            assert len(accts) == 1
            assert accts[0]["id"] == "yyb-100"
            assert any(p == "/login" for _, p, _ in seen)

            # Force fresh Bearer session so get_code exercises /integration/actions/get-code -> /wxapp/getCode fallback
            yyb_async.invalidate_endpoint_cache(ep_id)
            code_res = await yyb_async.get_code(ep_id, "yyb-100", "wxapp123", client=mock_client)
            assert code_res["code"] == "WX_CODE_777"
            assert any(p == "/integration/actions/get-code" for _, p, _ in seen)
            assert any(p == "/wxapp/getCode" for _, p, _ in seen)


@pytest.mark.anyio
async def test_yyb_qr_full_lifecycle_wxid_fail_ownership_expiry_cancel_race_and_proxy_ssrf(
    app,
) -> None:
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            admin_login = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            admin_hdrs = auth_headers(admin_login.json()["access_token"])

            # Register user1 and user2
            inv = (
                await ac.post(
                    "/api/admin/invites",
                    headers=admin_hdrs,
                    json={"kind": "limited", "max_uses": 5},
                )
            ).json()["code"]
            from tests.conftest import seed_email_otp

            c1 = seed_email_otp("qr1@test.local")
            u1 = (
                await ac.post(
                    "/api/auth/register",
                    json={
                        "email": "qr1@test.local",
                        "password": "Password123!",
                        "verification_code": c1,
                        "invite_code": inv,
                    },
                )
            ).json()
            c2 = seed_email_otp("qr2@test.local")
            u2 = (
                await ac.post(
                    "/api/auth/register",
                    json={
                        "email": "qr2@test.local",
                        "password": "Password123!",
                        "verification_code": c2,
                        "invite_code": inv,
                    },
                )
            ).json()
            u1_hdrs = auth_headers(u1["access_token"])
            u2_hdrs = auth_headers(u2["access_token"])
            u1_id = u1["user"]["id"]
            u2_id = u2["user"]["id"]

            # Grant hosting slots (new users default to slot_total=0)
            await ac.patch(f"/api/admin/users/{u1_id}", headers=admin_hdrs, json={"slot_total": 2})
            await ac.patch(f"/api/admin/users/{u2_id}", headers=admin_hdrs, json={"slot_total": 1})

            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=admin_hdrs,
                    json={
                        "kind": "yyb",
                        "name": "YYB QR Node",
                        "base_url": "http://192.168.1.90:8080",
                        "integration_token": "qr-tok",
                    },
                )
            ).json()
            ep_id = ep["id"]

            # Create a yyb_qr activity (no demo seed projects) and enroll u1 without bound account initially
            created_act = await ac.post(
                "/api/admin/activities",
                headers=admin_hdrs,
                json={
                    "project_key": "yyb:qr-test",
                    "channel": "yyb",
                    "category": "daily",
                    "name": "YYB QR Test Activity",
                    "bind_type": "yyb_qr",
                    "points_cost": 0,
                    "priority_cost": 0,
                    "status": "enabled",
                },
            )
            assert created_act.status_code == 201
            yyb_act = created_act.json()
            await ac.post(f"/api/activities/{yyb_act['id']}/enroll", headers=u1_hdrs, json={})

            qr_state = {
                "seq": 0,
                "poll_status": "waiting",
                "confirm_account": {"id": "yyb-acct-1", "nickname": "AliceYYB"},
                "last_qr_body": None,
                "pause_poll_event": None,
                "poll_entered_event": None,
            }

            async def yyb_handler(request: httpx.Request) -> httpx.Response:
                path = request.url.path
                if path == "/qr" and request.method == "POST":
                    qr_state["seq"] += 1
                    qr_state["last_qr_body"] = json.loads(request.content)
                    return httpx.Response(
                        200,
                        json={"code": 0, "data": {"session_id": f"up-qr-{qr_state['seq']}", "expires_in": 120}},
                    )
                if path.endswith("/image") and request.method == "GET":
                    return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nFAKEPNG", headers={"Content-Type": "image/png"})
                if path.endswith("/poll") and request.method == "GET":
                    if qr_state["poll_entered_event"] is not None:
                        qr_state["poll_entered_event"].set()
                    if qr_state["pause_poll_event"] is not None:
                        await qr_state["pause_poll_event"].wait()
                    return httpx.Response(200, json={"code": 0, "data": {"status": qr_state["poll_status"]}})
                if path.endswith("/confirm") and request.method == "POST":
                    return httpx.Response(200, json={"code": 0, "data": qr_state["confirm_account"]})
                return httpx.Response(404, json={"error": "not found"})

            orig_client = app.state.http_client
            mock_client = httpx.AsyncClient(
                transport=httpx.MockTransport(yyb_handler),
                follow_redirects=False,
            )
            app.state.http_client = mock_client
            try:
                # 1. Non-admin proxy.api_url stripped; admin proxy.api_url SSRF blocked
                non_admin_start = await ac.post(
                    "/api/activities/yyb-qr/start",
                    headers=u1_hdrs,
                    json={
                        "endpoint_id": ep_id,
                        "project_id": yyb_act["id"],
                        "proxy": {"mode": "api", "api_url": "http://169.254.169.254/"},
                    },
                )
                assert non_admin_start.status_code == 201
                assert "api_url" not in qr_state["last_qr_body"]
                assert qr_state["last_qr_body"]["product"] == "pcmgr"

                admin_ssrf = await ac.post(
                    "/api/activities/yyb-qr/start",
                    headers=admin_hdrs,
                    json={
                        "endpoint_id": ep_id,
                        "proxy": {"mode": "api", "api_url": "http://169.254.169.254/"},
                    },
                )
                assert admin_ssrf.status_code == 400
                assert admin_ssrf.json()["code"] == "SSRF_BLOCKED"

                # 2. QR image headers (Cache-Control: private, no-store) & ownership 403
                sid1 = non_admin_start.json()["session_id"]
                img_res = await ac.get(f"/api/activities/yyb-qr/{sid1}/image", headers=u1_hdrs)
                assert img_res.status_code == 200
                assert img_res.headers["cache-control"] == "private, no-store"
                assert img_res.content.startswith(b"\x89PNG")

                forbid_img = await ac.get(f"/api/activities/yyb-qr/{sid1}/image", headers=u2_hdrs)
                assert forbid_img.status_code == 403
                assert forbid_img.json()["code"] == "QR_SESSION_FORBIDDEN"
                forbid_status = await ac.get(f"/api/activities/yyb-qr/{sid1}/status", headers=u2_hdrs)
                assert forbid_status.status_code == 403
                forbid_cancel = await ac.post(f"/api/activities/yyb-qr/{sid1}/cancel", headers=u2_hdrs)
                assert forbid_cancel.status_code == 403

                # 3. Lifecycle: waiting -> scanned -> authorized -> confirm -> confirmed + slot + bound_account + enrollment link
                st_wait = await ac.get(f"/api/activities/yyb-qr/{sid1}/status", headers=u1_hdrs)
                assert st_wait.status_code == 200 and st_wait.json()["status"] == "waiting"

                qr_state["poll_status"] = "scanned"
                st_scan = await ac.get(f"/api/activities/yyb-qr/{sid1}/status", headers=u1_hdrs)
                assert st_scan.status_code == 200 and st_scan.json()["status"] == "scanned"

                qr_state["poll_status"] = "authorized"
                st_conf = await ac.get(f"/api/activities/yyb-qr/{sid1}/status", headers=u1_hdrs)
                assert st_conf.status_code == 200
                conf_json = st_conf.json()
                assert conf_json["status"] == "confirmed"
                assert conf_json["external_ref"] == "yyb-acct-1"
                assert conf_json["bound_account_id"] is not None

                with core_db.SessionLocal() as db:
                    u1_row = db.get(User, u1_id)
                    assert u1_row is not None and u1_row.slot_used == 1
                    enr = db.scalar(
                        select(ProjectEnrollment).where(
                            ProjectEnrollment.user_id == u1_id,
                            ProjectEnrollment.project_id == yyb_act["id"],
                        )
                    )
                    assert enr is not None
                    assert enr.bound_account_id == conf_json["bound_account_id"]

                # 4. wxid-only confirm payload -> 502 YYB_UPSTREAM_ERROR, session marked failed, slot NOT incremented
                s2 = (
                    await ac.post(
                        "/api/activities/yyb-qr/start",
                        headers=u1_hdrs,
                        json={"endpoint_id": ep_id},
                    )
                ).json()
                sid2 = s2["session_id"]
                qr_state["poll_status"] = "authorized"
                qr_state["confirm_account"] = {"wxid": "wxid_only_bad", "nickname": "Bad"}
                wx_fail = await ac.get(f"/api/activities/yyb-qr/{sid2}/status", headers=u1_hdrs)
                assert wx_fail.status_code == 502
                assert wx_fail.json()["code"] == "YYB_UPSTREAM_ERROR"

                with core_db.SessionLocal() as db:
                    s2_row = db.get(QrSession, sid2)
                    assert s2_row is not None and s2_row.status == "failed"
                    assert db.get(User, u1_id).slot_used == 1  # unchanged

                # 5. Expired session /image returns 410 QR_SESSION_CLOSED
                s3 = (
                    await ac.post(
                        "/api/activities/yyb-qr/start",
                        headers=u2_hdrs,
                        json={"endpoint_id": ep_id},
                    )
                ).json()
                sid3 = s3["session_id"]
                with core_db.SessionLocal() as db:
                    with atomic_write_tx(db):
                        s3_row = db.get(QrSession, sid3)
                        assert s3_row is not None
                        s3_row.expires_at = utc_iso(utc_now() - timedelta(seconds=10))
                exp_img = await ac.get(f"/api/activities/yyb-qr/{sid3}/image", headers=u2_hdrs)
                assert exp_img.status_code == 410
                assert exp_img.json()["code"] == "QR_SESSION_CLOSED"

                # 6. Concurrent poll_qr_status vs cancel_qr_session race -> remains cancelled, 0 slots allocated
                s4 = (
                    await ac.post(
                        "/api/activities/yyb-qr/start",
                        headers=u2_hdrs,
                        json={"endpoint_id": ep_id},
                    )
                ).json()
                sid4 = s4["session_id"]

                qr_state["poll_status"] = "authorized"
                qr_state["confirm_account"] = {"id": "yyb-race-acc", "nickname": "Race"}
                qr_state["poll_entered_event"] = asyncio.Event()
                qr_state["pause_poll_event"] = asyncio.Event()

                poll_task = asyncio.create_task(
                    qrcode_svc.poll_qr_status(sid4, u2["user"]["id"], http_client=app.state.http_client)
                )
                await asyncio.wait_for(qr_state["poll_entered_event"].wait(), timeout=5.0)

                # While poll_qr_status is in-flight upstream, cancel_qr_session commits cancelled
                cancel_res = await ac.post(f"/api/activities/yyb-qr/{sid4}/cancel", headers=u2_hdrs)
                assert cancel_res.status_code == 200
                assert cancel_res.json()["status"] == "cancelled"

                # Resume upstream poll -> confirm -> _commit_confirm sees terminal 'cancelled' and aborts bind
                qr_state["pause_poll_event"].set()
                poll_outcome = await poll_task
                assert poll_outcome.status == "cancelled"
                assert poll_outcome.bound_account_id is None

                with core_db.SessionLocal() as db:
                    u2_row = db.get(User, u2["user"]["id"])
                    assert u2_row is not None and u2_row.slot_used == 0
                    race_acct = db.scalar(
                        select(UserBoundAccount).where(UserBoundAccount.external_ref == "yyb-race-acc")
                    )
                    assert race_acct is None
            finally:
                app.state.http_client = orig_client
                await mock_client.aclose()
