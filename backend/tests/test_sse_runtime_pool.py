"""Tests for Area 4 (Part 2): EventBus, SSE tickets, LocalAsyncExecutor, APScheduler, AuditLogs & 24x QueuePool stress."""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.pool import QueuePool

from app.core import db as core_db
from app.core import scheduler as sched_mod
from app.core import security as sec_mod
from app.core.config import get_settings
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.core.security import sse_ticket_manager
from app.models import AuditLog, JobLog, RuntimeJob, TaskRun, User, UserBoundAccount
from app.services.events import EventBus, event_bus
from app.services.executor import LocalAsyncExecutor
from app.services.ledger import write_audit_log
from tests.conftest import auth_headers


@pytest.mark.anyio
async def test_event_bus_ring_buffer_last_event_id_and_post_restart_delivery() -> None:
    bus = EventBus(history_size=100, queue_size=200)

    # Publish 120 events -> ring buffer retains only last 100 (IDs 21..120)
    ids = [bus.publish_nowait("runtime", "log", {"seq": i}) for i in range(1, 121)]
    assert ids[0] == 1 and ids[-1] == 120

    sub_replay, replay = bus.subscribe_with_replay("runtime", last_event_id=115)
    try:
        assert [ev.id for ev in replay] == [116, 117, 118, 119, 120]
    finally:
        bus.unsubscribe("runtime", sub_replay)

    sub_full, replay_all = bus.subscribe_with_replay("runtime", last_event_id=0)
    try:
        assert len(replay_all) == 100
        assert replay_all[0].id == 21
        assert replay_all[-1].id == 120
    finally:
        bus.unsubscribe("runtime", sub_full)

    # Simulate process restart: fresh EventBus starts _seq at 1, client reconnects with stale Last-Event-ID=50
    restarted_bus = EventBus(history_size=100, queue_size=200)
    collected: list[str] = []

    async def _consume() -> None:
        async for chunk in restarted_bus.stream("runtime", last_event_id=50, heartbeat_seconds=5.0):
            collected.append(chunk)
            if "id: 2" in chunk:
                break

    consumer_task = asyncio.create_task(_consume())
    await asyncio.sleep(0.02)
    restarted_bus.publish_nowait("runtime", "log", {"msg": "after-restart-1"})
    restarted_bus.publish_nowait("runtime", "log", {"msg": "after-restart-2"})
    await asyncio.wait_for(consumer_task, timeout=3.0)
    await restarted_bus.close()

    joined = "".join(collected)
    assert ": connected" in joined
    assert "after-restart-1" in joined
    assert "after-restart-2" in joined


@pytest.mark.anyio
async def test_sse_tickets_rbac_runtime_stream_and_qr_terminal_autoclose(
    app,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_mono = [5000.0]
    monkeypatch.setattr(
        sec_mod,
        "time",
        SimpleNamespace(monotonic=lambda: fake_mono[0], time=time.time),
    )
    sse_ticket_manager.clear_all()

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

            inv = (
                await ac.post("/api/admin/invites", headers=admin_hdrs, json={"kind": "single"})
            ).json()["code"]
            from tests.conftest import seed_email_otp

            otp_code = seed_email_otp("sseuser@test.local")
            user_login = (
                await ac.post(
                    "/api/auth/register",
                    json={
                        "email": "sseuser@test.local",
                        "password": "Password123!",
                        "verification_code": otp_code,
                        "invite_code": inv,
                    },
                )
            ).json()
            user_hdrs = auth_headers(user_login["access_token"])
            await ac.patch(
                f"/api/admin/users/{user_login['user']['id']}",
                headers=admin_hdrs,
                json={"slot_total": 1},
            )

            # 1. Non-admin with valid SSE ticket gets 403 on /api/runtime/events
            u_ticket = (await ac.post("/api/sse/ticket", headers=user_hdrs)).json()["ticket"]
            forbid = await ac.get(f"/api/runtime/events?ticket={u_ticket}")
            assert forbid.status_code == 403
            assert forbid.json()["code"] == "FORBIDDEN_ADMIN_ONLY"

            # 2. Expired ticket fails 401 SSE_TICKET_INVALID
            exp_ticket_res = await ac.post("/api/sse/ticket", headers=admin_hdrs)
            assert exp_ticket_res.status_code == 200
            assert exp_ticket_res.json()["expires_in"] == 30
            exp_ticket = exp_ticket_res.json()["ticket"]
            fake_mono[0] += 35.0
            exp_fail = await ac.get(f"/api/runtime/events?ticket={exp_ticket}")
            assert exp_fail.status_code == 401
            assert exp_fail.json()["code"] == "SSE_TICKET_INVALID"

            # 3. Single-use admin ticket streams runtime events with proper SSE headers; reuse -> 401
            adm_ticket = (await ac.post("/api/sse/ticket", headers=admin_hdrs)).json()["ticket"]
            jobs = (await ac.get("/api/admin/runtime/jobs", headers=admin_hdrs)).json()["items"]
            vip_job = next(j for j in jobs if j["job_key"] == "vip.expire_cleanup")

            chunks: list[str] = []

            async def _trigger_and_close() -> None:
                await asyncio.sleep(0.05)
                await ac.post(f"/api/admin/runtime/jobs/{vip_job['id']}/run", headers=admin_hdrs)
                await asyncio.sleep(0.05)
                await event_bus.close()

            trigger_task = asyncio.create_task(_trigger_and_close())
            async with ac.stream("GET", f"/api/runtime/events?ticket={adm_ticket}") as resp:
                assert resp.status_code == 200
                assert resp.headers["cache-control"] == "no-cache"
                assert resp.headers["x-accel-buffering"] == "no"
                async for line in resp.aiter_lines():
                    chunks.append(line)
            await trigger_task

            stream_text = "\n".join(chunks)
            assert ": connected" in stream_text
            assert "event: task_run" in stream_text
            assert "event: log" in stream_text

            # Reusing already-consumed ticket fails 401 SSE_TICKET_INVALID
            reuse = await ac.get(f"/api/runtime/events?ticket={adm_ticket}")
            assert reuse.status_code == 401
            assert reuse.json()["code"] == "SSE_TICKET_INVALID"

            # 4. /api/activities/yyb-qr/{sid}/events auto-closes on terminal status (cancelled)
            event_bus.reopen()
            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=admin_hdrs,
                    json={
                        "kind": "yyb",
                        "name": "SSE QR YYB",
                        "base_url": "http://192.168.1.91:8080",
                        "integration_token": "tok",
                    },
                )
            ).json()

            async def yyb_qr_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/qr":
                    return httpx.Response(200, json={"code": 0, "data": {"session_id": "up-sse-1", "expires_in": 120}})
                return httpx.Response(200, json={"code": 0, "data": {"status": "waiting"}})

            orig_client = app.state.http_client
            mock_qr_client = httpx.AsyncClient(transport=httpx.MockTransport(yyb_qr_handler))
            app.state.http_client = mock_qr_client
            try:
                qr_start = (
                    await ac.post(
                        "/api/activities/yyb-qr/start",
                        headers=user_hdrs,
                        json={"endpoint_id": ep["id"]},
                    )
                ).json()
                sid = qr_start["session_id"]

                qr_ticket = (await ac.post("/api/sse/ticket", headers=user_hdrs)).json()["ticket"]
                qr_lines: list[str] = []

                async def _cancel_soon() -> None:
                    await asyncio.sleep(0.05)
                    await ac.post(f"/api/activities/yyb-qr/{sid}/cancel", headers=user_hdrs)

                c_task = asyncio.create_task(_cancel_soon())
                async with ac.stream(
                    "GET", f"/api/activities/yyb-qr/{sid}/events?ticket={qr_ticket}"
                ) as qresp:
                    assert qresp.status_code == 200
                    assert qresp.headers["cache-control"] == "no-cache"
                    assert qresp.headers["x-accel-buffering"] == "no"
                    # Stream terminates automatically on terminal status without closing event_bus
                    async for line in qresp.aiter_lines():
                        qr_lines.append(line)
                await c_task

                qr_text = "\n".join(qr_lines)
                assert "event: qr_status" in qr_text
                assert '"cancelled"' in qr_text
            finally:
                app.state.http_client = orig_client
                await mock_qr_client.aclose()


@pytest.mark.anyio
async def test_executor_failed_notification_runs_logs_and_audit_redaction(app) -> None:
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

            # Create an active-looking QL endpoint whose upstream returns 500 -> job fails & triggers NotificationService
            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=admin_hdrs,
                    json={
                        "kind": "qinglong",
                        "name": "Failing QL",
                        "base_url": "http://192.168.1.92:5700",
                        "client_id": "cid-fail",
                        "client_secret": "super-secret-value",
                    },
                )
            ).json()

            async def fail_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(500, json={"message": "upstream exploded"})

            orig_client = app.state.http_client
            mock_fail_client = httpx.AsyncClient(transport=httpx.MockTransport(fail_handler))
            app.state.http_client = mock_fail_client
            try:
                jobs = (await ac.get("/api/admin/runtime/jobs", headers=admin_hdrs)).json()["items"]
                ql_job = next(j for j in jobs if j["job_key"] == "ql.sync_tasks")

                sub, _ = event_bus.subscribe_with_replay("runtime", last_event_id=None)
                try:
                    run_res = await ac.post(
                        f"/api/admin/runtime/jobs/{ql_job['id']}/run",
                        headers=admin_hdrs,
                    )
                    assert run_res.status_code == 200
                    assert run_res.json()["ok"] is False
                    assert run_res.json()["run"]["status"] == "failed"

                    published_events: list[tuple[str, dict]] = []
                    while not sub.queue.empty():
                        item = sub.queue.get_nowait()
                        published_events.append((item.event, item.data))

                    event_names = [ev for ev, _ in published_events]
                    assert "task_run" in event_names
                    assert "log" in event_names
                    assert "notification" in event_names
                    notif_data = next(d for ev, d in published_events if ev == "notification")
                    assert notif_data["level"] == "error"
                finally:
                    event_bus.unsubscribe("runtime", sub)

                # Filter runs & logs
                runs_failed = (
                    await ac.get(
                        "/api/admin/runtime/runs?job_key=ql.sync_tasks&status=failed",
                        headers=admin_hdrs,
                    )
                ).json()
                assert runs_failed["total"] >= 1
                assert runs_failed["items"][0]["status"] == "failed"

                logs_err = (
                    await ac.get(
                        "/api/admin/runtime/logs?job_key=ql.sync_tasks&level=ERR",
                        headers=admin_hdrs,
                    )
                ).json()
                assert logs_err["total"] >= 1

                # Verify audit_logs redacts sensitive keys to "***" and filters cleanly
                with core_db.SessionLocal() as db:
                    admin_user = db.scalar(select(User).where(User.role == "admin"))
                    assert admin_user is not None
                    with atomic_write_tx(db):
                        write_audit_log(
                            db,
                            admin_user,
                            action="test.secret_redaction",
                            target_type="custom",
                            target_id="99",
                            before_obj={"client_secret": "plain-before", "token": "tok-1"},
                            after_obj={"password": "plain-after", "safe": "visible"},
                            request_id="req-redact-1",
                        )

                audits = (
                    await ac.get(
                        "/api/admin/audit-logs?action=test.secret_redaction&request_id=req-redact-1",
                        headers=admin_hdrs,
                    )
                ).json()
                assert audits["total"] == 1
                item = audits["items"][0]
                assert "plain-before" not in item["before_summary"]
                assert "tok-1" not in item["before_summary"]
                assert "plain-after" not in item["after_summary"]
                assert "***" in item["after_summary"]
                assert "visible" in item["after_summary"]
                assert ep["id"] > 0
            finally:
                app.state.http_client = orig_client
                await mock_fail_client.aclose()


@pytest.mark.anyio
async def test_apscheduler_vip_cleanup_and_concurrent_toggle(
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TASKDECK_ENABLE_SCHEDULER", "true")
    get_settings.cache_clear()
    from app.main import create_app

    sched_app = create_app()
    try:
        async with sched_app.router.lifespan_context(sched_app):
            assert sched_mod.scheduler_status_label() == "running"
            assert sched_mod._scheduler is not None

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=sched_app),
                base_url="http://testserver",
            ) as ac:
                admin_login = await ac.post(
                    "/api/auth/login",
                    json={"email": "admin@test.local", "password": "AdminPass123!"},
                )
                admin_hdrs = auth_headers(admin_login.json()["access_token"])

                # Create 2 users: one expired VIP2 with bound account, one active VIP1
                inv = (
                    await ac.post(
                        "/api/admin/invites",
                        headers=admin_hdrs,
                        json={"kind": "limited", "max_uses": 3},
                    )
                ).json()["code"]
                from tests.conftest import seed_email_otp

                otp_exp = seed_email_otp("expvip@test.local")
                u_exp = (
                    await ac.post(
                        "/api/auth/register",
                        json={
                            "email": "expvip@test.local",
                            "password": "Password123!",
                            "verification_code": otp_exp,
                            "invite_code": inv,
                        },
                    )
                ).json()["user"]
                otp_act = seed_email_otp("actvip@test.local")
                u_act = (
                    await ac.post(
                        "/api/auth/register",
                        json={
                            "email": "actvip@test.local",
                            "password": "Password123!",
                            "verification_code": otp_act,
                            "invite_code": inv,
                        },
                    )
                ).json()["user"]

                ep = (
                    await ac.post(
                        "/api/admin/endpoints",
                        headers=admin_hdrs,
                        json={"kind": "yyb", "name": "Sched YYB", "base_url": "http://192.168.1.93:8080"},
                    )
                ).json()

                with core_db.SessionLocal() as db:
                    with atomic_write_tx(db):
                        row_exp = db.get(User, u_exp["id"])
                        row_act = db.get(User, u_act["id"])
                        assert row_exp is not None and row_act is not None
                        row_exp.vip_level = 2
                        row_exp.vip_expire = utc_iso(utc_now() - timedelta(hours=1))
                        row_exp.slot_used = 1
                        row_act.vip_level = 1
                        row_act.vip_expire = utc_iso(utc_now() + timedelta(days=10))
                        db.add(
                            UserBoundAccount(
                                user_id=u_exp["id"],
                                endpoint_id=ep["id"],
                                channel="yyb",
                                external_ref="keep-me",
                                nickname="Retained",
                                status="active",
                                created_at=utc_iso(),
                                updated_at=utc_iso(),
                            )
                        )

                # Run VIP expiry cleanup via LocalAsyncExecutor
                executor = LocalAsyncExecutor()
                vip_run = await executor.run_vip_expiry_cleanup(
                    trigger_type="schedule",
                    triggered_by="scheduler",
                )
                assert vip_run.status == "success"

                with core_db.SessionLocal() as db:
                    assert db.get(User, u_exp["id"]).vip_level == 0
                    assert db.get(User, u_act["id"]).vip_level == 1
                    retained = db.scalar(
                        select(UserBoundAccount).where(UserBoundAccount.user_id == u_exp["id"])
                    )
                    assert retained is not None
                    assert db.get(TaskRun, vip_run.id) is not None

                # Concurrent toggle on runtime job with active APScheduler
                jobs = (await ac.get("/api/admin/runtime/jobs", headers=admin_hdrs)).json()["items"]
                target_job = next(j for j in jobs if j["job_key"] == "ql.sync_tasks")
                jid = target_job["id"]

                toggles = await asyncio.gather(
                    *(
                        ac.post(f"/api/admin/runtime/jobs/{jid}/toggle", headers=admin_hdrs)
                        for _ in range(8)
                    )
                )
                assert all(r.status_code == 200 for r in toggles)

                # Final DB enabled state and APScheduler presence must converge consistently
                with core_db.SessionLocal() as db:
                    db_job = db.get(RuntimeJob, jid)
                    assert db_job is not None
                    aps_job = sched_mod._scheduler.get_job(f"runtime_job:{jid}")
                    if db_job.enabled:
                        assert aps_job is not None
                    else:
                        assert aps_job is None

                audits = (
                    await ac.get(
                        "/api/admin/audit-logs?action=admin.runtime.toggle_job",
                        headers=admin_hdrs,
                    )
                ).json()
                assert audits["total"] == 8
    finally:
        sched_mod.stop_scheduler()
    assert sched_mod.scheduler_status_label() == "standby"


@pytest.mark.anyio
async def test_24x_concurrent_async_route_queuepool_stress(app) -> None:
    pool = core_db.engine.pool
    assert isinstance(pool, QueuePool)
    assert pool.size() == 5
    assert pool._max_overflow == 10  # max 15 total connections

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            admin_login = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            hdrs = auth_headers(admin_login.json()["access_token"])

            ep = (
                await ac.post(
                    "/api/admin/endpoints",
                    headers=hdrs,
                    json={
                        "kind": "yyb",
                        "name": "Stress YYB",
                        "base_url": "http://192.168.1.95:8080",
                        "integration_token": "stress-tok",
                    },
                )
            ).json()
            ep_id = ep["id"]

            # Slow upstream MockTransport (0.15s per call): if any DB session were held across await,
            # 24 concurrent requests would exhaust the 15-connection QueuePool.
            async def slow_handler(request: httpx.Request) -> httpx.Response:
                await asyncio.sleep(0.15)
                if request.url.path == "/accounts":
                    return httpx.Response(200, json={"code": 0, "data": [{"id": "1"}]})
                if request.url.path in ("/api/qinglong/status", "/api/version"):
                    return httpx.Response(200, json={"code": 0, "data": {"ok": True}})
                return httpx.Response(404, json={})

            orig_client = app.state.http_client
            mock_slow_client = httpx.AsyncClient(
                transport=httpx.MockTransport(slow_handler),
                follow_redirects=False,
            )
            app.state.http_client = mock_slow_client
            try:
                tasks = [
                    ac.post(f"/api/admin/endpoints/{ep_id}/check", headers=hdrs)
                    for _ in range(24)
                ] + [
                    ac.get("/api/admin/runtime/jobs", headers=hdrs),
                    ac.get("/api/health"),
                ]
                responses = await asyncio.gather(*tasks)
                assert len(responses) == 26
                assert all(r.status_code == 200 for r in responses)
                assert all(r.json()["ok"] is True for r in responses[:24])
                assert pool.checkedout() == 0
            finally:
                app.state.http_client = orig_client
                await mock_slow_client.aclose()
