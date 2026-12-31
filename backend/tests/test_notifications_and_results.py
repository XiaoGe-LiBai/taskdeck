"""Tests for notifications center, activity results idempotent payout, and change password."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import create_invite_and_register, login_admin


def test_activity_results_idempotent_payout_and_notifications(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_info, headers = create_invite_and_register(client, admin_hdrs, "winner@example.com", "Password123!")
    user_id = user_info["user"]["id"]

    yyb = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={"kind": "yyb", "name": "YYB-Prize", "base_url": "http://127.0.0.1:8000"},
    )
    assert yyb.status_code in (200, 201), yyb.text
    act = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "prize_demo",
            "name": "开奖测试活动",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb.json()["id"],
        },
    )
    assert act.status_code == 201, act.text
    act_id = act.json()["id"]

    payload = {
        "items": [
            {
                "user_id": user_id,
                "prize_name": "足金小金羊",
                "reward_points": 500,
                "idempotency_key": "prize-demo-001",
                "auto_pay": True,
            }
        ]
    }
    r1 = client.post(f"/api/admin/activities/{act_id}/results", headers=admin_hdrs, json=payload)
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"ok": True, "created": 1, "skipped": 0, "paid": 1}

    # Re-importing with same idempotency_key must skip without double payout
    r2 = client.post(f"/api/admin/activities/{act_id}/results", headers=admin_hdrs, json=payload)
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"ok": True, "created": 0, "skipped": 1, "paid": 0}

    res_list = client.get(f"/api/activities/{act_id}/results", headers=headers)
    assert res_list.status_code == 200
    assert len(res_list.json()["my_results"]) == 1
    assert res_list.json()["my_results"][0]["status"] == "paid"

    notif = client.get("/api/notifications", headers=headers)
    assert notif.status_code == 200
    assert notif.json()["unread_count"] == 1
    nid = notif.json()["items"][0]["id"]

    mr = client.post(f"/api/notifications/{nid}/read", headers=headers)
    assert mr.status_code == 200
    notif2 = client.get("/api/notifications", headers=headers)
    assert notif2.json()["unread_count"] == 0


def test_self_service_change_password(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    _, headers = create_invite_and_register(client, admin_hdrs, "pwduser@example.com", "OldPass123!")

    bad = client.post(
        "/api/auth/change-password",
        headers=headers,
        json={"current_password": "WrongPassword", "new_password": "NewPass456!"},
    )
    assert bad.status_code == 400

    ok = client.post(
        "/api/auth/change-password",
        headers=headers,
        json={"current_password": "OldPass123!", "new_password": "NewPass456!"},
    )
    assert ok.status_code == 200, ok.text

    # Login with new password succeeds
    login_res = client.post(
        "/api/auth/login",
        json={"email": "pwduser@example.com", "password": "NewPass456!"},
    )
    assert login_res.status_code == 200
