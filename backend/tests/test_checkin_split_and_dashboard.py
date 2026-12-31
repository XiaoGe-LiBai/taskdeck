"""Tests for mutually exclusive daily/surprise check-in (二选一), balance floor guard, calendar API, and clean dashboard."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.models import PointsTransaction
from tests.conftest import create_invite_and_register, login_admin


def test_mutually_exclusive_checkin_floor_guard_and_calendar(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "either_or@test.local", nickname="EitherOr", points=20
    )
    assert user_body["user"]["slot_total"] == 2

    # Admin configures negative-only surprise pool [-50]
    upd = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"checkin_surprise_pool": [-50]}},
    )
    assert upd.status_code == 200

    # 1. Surprise check-in with balance=20 and pool=[-50] -> clamped to -20, balance=0 (never negative!)
    s1 = client.post("/api/points/check-in", headers=user_hdrs, json={"kind": "gamble"})
    assert s1.status_code == 200
    assert s1.json()["reward"] == -20
    assert s1.json()["balance"] == 0

    # 2. Daily check-in on the SAME day MUST be blocked (409 二选一)!
    d1 = client.post("/api/points/check-in", headers=user_hdrs, json={"kind": "daily"})
    assert d1.status_code == 409
    assert d1.json()["code"] == "CHECKIN_ALREADY_DONE"

    # 3. Verify calendar endpoint /api/checkin/calendar?month=YYYY-MM
    today_ym = s1.json()["date"][:7]
    cal = client.get(f"/api/checkin/calendar?month={today_ym}", headers=user_hdrs)
    assert cal.status_code == 200
    cal_data = cal.json()
    assert cal_data["checked_in_today"] is True
    today_item = next(d for d in cal_data["days"] if d["is_today"])
    assert today_item["surprise_done"] is True
    assert today_item["daily_done"] is False
    assert today_item["surprise_reward"] == -20
    assert today_item["daily_reward"] is None

    # 4. Verify points_transactions records checkin_surprise with signed amount & balance_after=0
    with core_db.SessionLocal() as db:
        tx = db.scalar(
            select(PointsTransaction).where(
                PointsTransaction.user_id == user_body["user"]["id"],
                PointsTransaction.tx_type == "checkin_surprise",
            )
        )
        assert tx is not None
        assert tx.amount == -20
        assert tx.balance_after == 0


def test_dashboard_hides_system_logs_and_integrations_for_ordinary_user(
    client: TestClient,
) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "clean_dash@test.local", nickname="CleanDash"
    )

    u_dash = client.get("/api/dashboard", headers=user_hdrs).json()
    assert u_dash["recent_logs"] == []
    assert u_dash["integrations"] == []
    assert u_dash["active_jobs"] == 0
    assert u_dash["total_jobs"] == 0
    assert "Argon2id" not in (u_dash.get("announcement_content") or "")
    assert "SQLite" not in (u_dash.get("announcement_content") or "")

    a_dash = client.get("/api/dashboard", headers=admin_hdrs).json()
    assert len(a_dash["integrations"]) == 2


def test_vip_lucky_flip_daily_limit_and_unchanged_daily_cap(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "flip_vip@test.local", nickname="FlipVip"
    )
    uid = user_body["user"]["id"]

    # VIP0 -> 3 plays/day, daily_cap 300
    s0 = client.get("/api/points/summary", headers=user_hdrs).json()
    assert s0["lucky_flip"]["daily_limit"] == 3
    assert s0["lucky_flip"]["cooldown_seconds"] == 30
    assert s0["lucky_flip"]["daily_cap"] == 300

    # VIP1 -> 4 plays/day, 1.3x signin_mult, daily_cap 300
    client.patch(f"/api/admin/users/{uid}", headers=admin_hdrs, json={"vip_level": 1})
    s1 = client.get("/api/points/summary", headers=user_hdrs).json()
    assert s1["lucky_flip"]["daily_limit"] == 4
    assert s1["signin_mult"] == 1.3
    assert s1["lucky_flip"]["daily_cap"] == 300

    # VIP2 -> 5 plays/day, 1.6x signin_mult, daily_cap 300
    client.patch(f"/api/admin/users/{uid}", headers=admin_hdrs, json={"vip_level": 2})
    s2 = client.get("/api/points/summary", headers=user_hdrs).json()
    assert s2["lucky_flip"]["daily_limit"] == 5
    assert s2["signin_mult"] == 1.6
    assert s2["lucky_flip"]["daily_cap"] == 300
