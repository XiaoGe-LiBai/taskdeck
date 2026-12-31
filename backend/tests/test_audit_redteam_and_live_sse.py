"""Red-Team audit regression tests + Phase 2 isolated full-lifecycle E2E tests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.models import JobLog, Project, RuntimeJob, User, UserBoundAccount
from app.services import qinglong_async
from app.services.executor import LocalAsyncExecutor
from tests.conftest import create_invite_and_register, login_admin

PREFIX = "TD_AUDIT_20261230_2342_"


def test_friend_activity_live_status_redacts_secrets_and_isolates_users(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    u1_body, u1_hdrs = create_invite_and_register(
        client, admin_hdrs, f"{PREFIX.lower()}live1@test.local", nickname="LiveUser1", points=500
    )
    u2_body, u2_hdrs = create_invite_and_register(
        client, admin_hdrs, f"{PREFIX.lower()}live2@test.local", nickname="LiveUser2", points=500
    )

    act_res = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": f"{PREFIX.lower()}live_proj",
            "channel": "yyb",
            "category": "daily",
            "name": f"{PREFIX}Live Activity",
            "bind_type": "yyb_qr",
            "points_cost": 100,
        },
    )
    assert act_res.status_code == 201
    act_id = act_res.json()["id"]

    # User 1 enrolls; User 2 does NOT enroll
    enr = client.post(f"/api/activities/{act_id}/enroll", headers=u1_hdrs, json={})
    assert enr.status_code == 200

    # Insert a JobLog containing a secret token for this project key to verify redaction
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        db.add(
            JobLog(
                job_key=f"{PREFIX.lower()}live_proj",
                level="INFO",
                channel="qinglong",
                message="sync ok YYB_PROTOCOL_TOKEN=supersecret123456 done",
                created_at=utc_iso(),
            )
        )

    # User 1 sees enrolled status & redacted log
    live1 = client.get("/api/activities/live-status", headers=u1_hdrs)
    assert live1.status_code == 200
    data1 = live1.json()
    assert data1["statuses"].get(str(act_id)) == "enrolled"
    log_msgs = [l["message"] for l in data1["logs"]]
    assert any("YYB_PROTOCOL_TOKEN=***" in m for m in log_msgs)
    assert not any("supersecret123456" in m for m in log_msgs)

    # User 2 must NOT see User 1's enrolled activity or logs (IDOR isolation)
    live2 = client.get("/api/activities/live-status", headers=u2_hdrs)
    assert live2.status_code == 200
    assert live2.json() == {"statuses": {}, "logs": []}


@pytest.mark.anyio
async def test_executor_daidai_channel_standby_skips_cleanly(app) -> None:
    async with app.router.lifespan_context(app):
        with core_db.SessionLocal() as db, atomic_write_tx(db):
            job = RuntimeJob(
                job_key=f"{PREFIX.lower()}daidai_sync",
                name=f"{PREFIX}Daidai Sync Test",
                channel="daidai",
                cron_expr="0 */6 * * *",
                enabled=True,
                status="standby",
                created_at=utc_iso(),
            )
            db.add(job)
            db.flush()
            job_id = job.id

        executor = LocalAsyncExecutor()
        run_row = await executor.dispatch(job_id, trigger_type="manual", triggered_by="audit")
        assert run_row is not None
        assert run_row.status == "skipped"
        assert "STANDBY" in (run_row.output_excerpt or "")


def test_phase2_multi_user_rbac_cards_vip_and_yyb_aggregation(client: TestClient) -> None:
    """Phase 2 full E2E: multi-user RBAC, card concurrency, Pro/Supreme VIP, YYB_SERVER vs @ format."""
    _, admin_hdrs = login_admin(client)

    # 1. Create 5 isolated normal users + verify RBAC 403 on /api/admin/*
    users = []
    for i in range(1, 6):
        u_body, u_hdrs = create_invite_and_register(
            client,
            admin_hdrs,
            f"{PREFIX.lower()}user{i}@test.local",
            nickname=f"{PREFIX}U{i}",
            points=5000,
        )
        users.append((u_body["user"], u_hdrs))
        assert u_body["user"]["role"] == "user"
        assert u_body["user"]["slot_total"] == 2
        assert client.get("/api/admin/users", headers=u_hdrs).status_code == 403
        assert client.get("/api/admin/settings", headers=u_hdrs).status_code == 403

    # 2. Logout-all invalidates previous token
    u5_profile, u5_hdrs = users[4]
    lo = client.post("/api/auth/logout-all", headers=u5_hdrs)
    assert lo.status_code == 200
    assert client.get("/api/auth/me", headers=u5_hdrs).status_code == 401

    # 3. Card batch generate + concurrent redeem race (only 1 winner!)
    batch = client.post(
        "/api/admin/cards/batch",
        headers=admin_hdrs,
        json={"count": 3, "points_value": 250, "prefix": "AUD", "channel_tag": "audit"},
    )
    assert batch.status_code == 201
    codes = batch.json()["codes"]
    assert len(codes) == 3

    barrier = threading.Barrier(4)

    def _redeem_race(hdrs: dict[str, str]) -> int:
        barrier.wait()
        return client.post("/api/points/redeem", headers=hdrs, json={"code": codes[0]}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_redeem_race, [users[i][1] for i in range(4)]))
    assert results.count(200) == 1
    assert results.count(400) + results.count(409) == 3

    # Card list returns ONLY masks, never plaintext
    card_list = client.get("/api/admin/cards", headers=admin_hdrs, params={"channel_tag": "audit"}).json()
    for item in card_list["items"]:
        assert item["code_mask"] not in codes

    # 4. VIP1 PRO & VIP2 SUPREME purchase from products SSOT
    prods = client.get("/api/points/summary", headers=users[0][1]).json()["products"]
    pro_prod = next(p for p in prods if p["product_type"] == "vip" and p.get("target_vip_level") == 1)
    sup_prod = next(p for p in prods if p["product_type"] == "vip" and p.get("target_vip_level") == 2)

    # Give user1 & user2 enough points to purchase Pro and Supreme
    client.post(f"/api/admin/users/{users[0][0]['id']}/adjust-points", headers=admin_hdrs, json={"delta": 20000, "note": "audit"})
    client.post(f"/api/admin/users/{users[1][0]['id']}/adjust-points", headers=admin_hdrs, json={"delta": 20000, "note": "audit"})

    p1 = client.post("/api/points/purchase", headers=users[0][1], json={"product_id": pro_prod["id"]})
    assert p1.status_code == 200
    me1 = client.get("/api/auth/me", headers=users[0][1]).json()
    assert me1["vip_level"] == 1
    assert me1["vip_code"] == "PRO"

    p2 = client.post("/api/points/purchase", headers=users[1][1], json={"product_id": sup_prod["id"]})
    assert p2.status_code == 200
    me2 = client.get("/api/auth/me", headers=users[1][1]).json()
    assert me2["vip_level"] == 2
    assert me2["vip_code"] == "SUPREME"

    # 5. Verify YYB_SERVER newline format vs custom @ format
    yyb_val = qinglong_async.format_account_refs_value(
        ["pcmgr:10001", "pcmgr:10002"], fmt="server_lines", server_prefix="yyb-go:8000"
    )
    assert yyb_val == "yyb-go:8000@pcmgr:10001\nyyb-go:8000@pcmgr:10002"

    at_val = qinglong_async.format_account_refs_value(
        ["wxid_aaa", "wxid_bbb"], fmt="at", server_prefix="yyb-go:8000"
    )
    assert at_val == "wxid_aaa@wxid_bbb"
