"""End-to-end v2 API smoke test covering friend & admin core workflows."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import create_invite_and_register, login_admin


def test_v2_end_to_end_smoke_flow(client: TestClient) -> None:
    # 1. Health, site-info & OpenAPI
    health = client.get("/api/health")
    assert health.status_code == 200
    h_json = health.json()
    assert h_json["status"] == "ok"
    assert h_json["database"] == "sqlite-wal"
    assert h_json["runtime"] == "ACTIVE"

    site = client.get("/api/site-info")
    assert site.status_code == 200
    assert site.json()["integrations"] == {
        "qinglong": "STANDBY",
        "daidai": "STANDBY",
        "yyb": "STANDBY",
    }

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    paths = openapi.json()["paths"]
    assert "/api/dashboard" in paths
    assert "/api/auth/login" in paths
    assert "/api/activities/yyb-qr/start" in paths
    assert "/api/runtime/events" in paths

    # 2. Admin login & friend registration via invite code
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client,
        admin_hdrs,
        "friend@test.local",
        nickname="Friend",
    )
    assert user_body["user"]["member_no"].startswith("TD-")
    assert user_body["user"]["role"] == "user"

    # 3. Dashboard & points summary + daily check-in
    dash = client.get("/api/dashboard", headers=user_hdrs)
    assert dash.status_code == 200
    assert dash.json()["checked_in_today"] is False

    checkin = client.post("/api/points/check-in", headers=user_hdrs, json={"kind": "daily"})
    assert checkin.status_code == 200
    assert checkin.json()["reward"] == 100
    assert checkin.json()["balance"] == 100

    summary = client.get("/api/points/summary", headers=user_hdrs)
    assert summary.status_code == 200
    assert summary.json()["checked_in_today"] is True
    assert len(summary.json()["products"]) >= 3

    # 4. Card batch creation & user redemption
    batch = client.post(
        "/api/admin/cards/batch",
        headers=admin_hdrs,
        json={"count": 1, "points_value": 500, "channel_tag": "smoke"},
    )
    assert batch.status_code == 201
    code = batch.json()["codes"][0]

    redeem = client.post("/api/points/redeem", headers=user_hdrs, json={"code": code})
    assert redeem.status_code == 200
    assert redeem.json()["balance"] == 600

    # 5. Create a real paid activity (no demo seed projects) -> enroll -> preferences -> cancel/refund
    created_act = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "smoke:paid-act",
            "channel": "yyb",
            "category": "snipe",
            "name": "Smoke Paid Activity",
            "description": "Created explicitly by smoke test",
            "bind_type": "yyb_qr",
            "points_cost": 100,
            "priority_cost": 50,
            "status": "enabled",
        },
    )
    assert created_act.status_code == 201
    acts = client.get("/api/activities", headers=user_hdrs)
    assert acts.status_code == 200
    paid_act = next(a for a in acts.json()["items"] if a["points_cost"] > 0)

    enroll = client.post(
        f"/api/activities/{paid_act['id']}/enroll",
        headers=user_hdrs,
        json={"use_priority": False},
    )
    assert enroll.status_code == 200
    assert enroll.json()["enrolled"] is True
    assert enroll.json()["paid_points"] == paid_act["points_cost"]

    # Deprecated preferences endpoint removed (P-09) -> must return 404/405
    pref = client.put(
        f"/api/activities/{paid_act['id']}/preferences",
        headers=user_hdrs,
        json={"preferred_window": "12:00"},
    )
    assert pref.status_code in (404, 405)

    cancel = client.post(f"/api/activities/{paid_act['id']}/cancel", headers=user_hdrs)
    assert cancel.status_code == 200
    assert cancel.json()["enrolled"] is False
    assert cancel.json()["refunded"] == paid_act["points_cost"]
    assert cancel.json()["balance"] == 600

    # 6. Me accounts (new user starts with default_user_slots=2 -> buying slot-1 yields 3)
    me_accts = client.get("/api/me/accounts", headers=user_hdrs)
    assert me_accts.status_code == 200
    assert me_accts.json()["slot_used"] == 0
    assert me_accts.json()["slot_total"] == 2
    assert me_accts.json()["can_bind_more"] is True

    adj = client.post(
        f"/api/admin/users/{user_body['user']['id']}/adjust-points",
        headers=admin_hdrs,
        json={"delta": 400, "note": "grant for slot"},
    )
    assert adj.status_code == 200
    slot_prod = next(p for p in summary.json()["products"] if p["code"] == "slot-1")
    buy_slot = client.post(
        "/api/points/purchase",
        headers=user_hdrs,
        json={"product_id": slot_prod["id"]},
    )
    assert buy_slot.status_code == 200
    me_accts_after = client.get("/api/me/accounts", headers=user_hdrs)
    assert me_accts_after.status_code == 200
    assert me_accts_after.json()["slot_total"] == 3
    assert me_accts_after.json()["slot_effective"] == 3
    assert me_accts_after.json()["can_bind_more"] is True

    # 7. Admin runtime jobs, manual trigger, runs, logs & audit logs
    jobs = client.get("/api/admin/runtime/jobs", headers=admin_hdrs)
    assert jobs.status_code == 200
    vip_job = next(j for j in jobs.json()["items"] if j["job_key"] == "vip.expire_cleanup")

    run_res = client.post(f"/api/admin/runtime/jobs/{vip_job['id']}/run", headers=admin_hdrs)
    assert run_res.status_code == 200
    assert run_res.json()["ok"] is True
    assert run_res.json()["run"]["status"] == "success"

    runs = client.get("/api/admin/runtime/runs", headers=admin_hdrs)
    assert runs.status_code == 200
    assert runs.json()["total"] >= 1

    logs = client.get("/api/admin/runtime/logs", headers=admin_hdrs)
    assert logs.status_code == 200
    assert logs.json()["total"] >= 1

    audits = client.get("/api/admin/audit-logs", headers=admin_hdrs)
    assert audits.status_code == 200
    assert audits.json()["total"] >= 1
