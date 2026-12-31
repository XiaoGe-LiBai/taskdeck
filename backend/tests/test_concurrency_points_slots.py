"""Tests for Area 2: Concurrency safety, checkin, lucky_flip, cards, ledger, activities, VIP, slots & payments."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.pool import QueuePool

from app.core import db as core_db
from app.core.crypto import hash_card_code
from app.core.db import atomic_write_tx, shanghai_today, utc_iso, utc_now
from app.core.errors import AppError
from app.core.scheduler import expire_overdue_vips
from app.models import (
    AuditLog,
    Card,
    CheckinRecord,
    Order,
    PointsTransaction,
    Product,
    Project,
    ProjectEnrollment,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.services.ledger import (
    allocate_slot_atomic,
    credit_points,
    refund_enrollment_atomic,
)
from app.services.vip import apply_activity_discount, calc_checkin_reward
from tests.conftest import create_invite_and_register, login_admin


def _barrier_requests(
    client: TestClient,
    method: str,
    url: str,
    n: int,
    *,
    headers: dict[str, str],
    json_body: dict | None = None,
) -> list[httpx.Response]:
    barrier = threading.Barrier(n)

    def _worker() -> httpx.Response:
        with httpx.Client(transport=client._transport, base_url=str(client.base_url)) as c:
            barrier.wait(timeout=10)
            return c.request(method, url, headers=headers, json=json_body)

    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_worker) for _ in range(n)]
        return [f.result(timeout=20) for f in futures]


def test_concurrent_checkin_single_winner_and_idempotency(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "chk@test.local")
    uid = user_body["user"]["id"]

    resps = _barrier_requests(
        client,
        "POST",
        "/api/points/check-in",
        10,
        headers=user_hdrs,
        json_body={"kind": "daily"},
    )
    codes = [r.status_code for r in resps]
    assert codes.count(200) == 1
    assert codes.count(409) == 9
    for r in resps:
        if r.status_code == 409:
            assert r.json()["code"] == "CHECKIN_ALREADY_DONE"

    today_val = shanghai_today()
    with core_db.SessionLocal() as db:
        cnt = db.scalar(select(func.count(CheckinRecord.id)).where(CheckinRecord.user_id == uid))
        assert cnt == 1
        txs = db.scalars(
            select(PointsTransaction).where(
                PointsTransaction.user_id == uid,
                PointsTransaction.idempotency_key == f"checkin:{uid}:{today_val}:daily",
            )
        ).all()
        assert len(txs) == 1
        assert txs[0].amount == 100
        assert txs[0].balance_after == 100


def test_gamble_checkin_non_negative_and_unmultiplied_by_vip2(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "gamble@test.local")
    uid = user_body["user"]["id"]

    future_exp = utc_iso(utc_now() + timedelta(days=30))
    patch = client.patch(
        f"/api/admin/users/{uid}",
        headers=admin_hdrs,
        json={"vip_level": 2, "vip_expire": future_exp},
    )
    assert patch.status_code == 200

    # Force secrets.choice to pick max (70) and verify VIP2 1.6x does NOT multiply it
    monkeypatch.setattr("app.api.checkin.secrets.choice", lambda pool: pool[-1])
    res = client.post("/api/points/check-in", headers=user_hdrs, json={"kind": "gamble"})
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "gamble"
    assert body["reward"] == 70
    assert body["balance"] == 70


def test_vip_daily_checkin_math_floor_on_base_plus_streak_only(client: TestClient) -> None:
    # Direct unit verification of floor rounding (101 + 20) * 1.25 = 151.25 -> 151
    assert calc_checkin_reward(101, 20, 1.25) == 151
    assert calc_checkin_reward(101, 20, 1.5) == 181

    _, admin_hdrs = login_admin(client)
    # Set odd base reward 101 so floor behavior is exercised end-to-end
    s_res = client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"checkin_base_reward": 101}},
    )
    assert s_res.status_code == 200

    # Create VIP1 user with 2 prior days' checkins -> today is day 3 (streak_bonus = 20)
    u1_body, u1_hdrs = create_invite_and_register(client, admin_hdrs, "vip1chk@test.local")
    u1_id = u1_body["user"]["id"]
    future_exp = utc_iso(utc_now() + timedelta(days=30))
    client.patch(
        f"/api/admin/users/{u1_id}",
        headers=admin_hdrs,
        json={"vip_level": 1, "vip_expire": future_exp},
    )

    today = shanghai_today()
    from datetime import date

    d0 = date.fromisoformat(today)
    with core_db.SessionLocal() as db:
        with atomic_write_tx(db):
            for offset in (1, 2):
                db.add(
                    CheckinRecord(
                        user_id=u1_id,
                        date=(d0 - timedelta(days=offset)).isoformat(),
                        kind="daily",
                        reward=100,
                        created_at=utc_iso(),
                    )
                )

    res = client.post("/api/points/check-in", headers=u1_hdrs, json={"kind": "daily"})
    assert res.status_code == 200
    # floor((101 + 20) * 1.3) = floor(157.3) = 157
    assert res.json()["streak_days"] == 3
    assert res.json()["reward"] == 157


def test_lucky_flip_cooldown_race_daily_limit_and_daily_cap(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(client, admin_hdrs, "flip1@test.local")

    # Pin reward to 20 for the cooldown race so 3 plays stay under daily_cap=300
    monkeypatch.setattr("app.api.points.secrets.choice", lambda cands: 20 if 20 in cands else cands[0])

    # Concurrent Barrier(5) race under 30s cooldown -> 1 win (200), 4 cooldown (429 + Retry-After)
    race = _barrier_requests(
        client,
        "POST",
        "/api/points/minigames/lucky-flip",
        5,
        headers=user_hdrs,
        json_body={"choice": "card-1"},
    )
    statuses = [r.status_code for r in race]
    assert statuses.count(200) == 1
    assert statuses.count(429) == 4
    for r in race:
        if r.status_code == 429:
            assert r.json()["code"] == "MINIGAME_COOLDOWN"
            assert int(r.headers["Retry-After"]) >= 1

    # Immediate sequential retry also 429
    too_soon = client.post(
        "/api/points/minigames/lucky-flip",
        headers=user_hdrs,
        json={"choice": "card-2"},
    )
    assert too_soon.status_code == 429

    # Set cooldown=0 via settings to test 3/day limit and max_single=150
    client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"lucky_flip_cooldown_seconds": 0}},
    )
    monkeypatch.setattr("app.api.points.secrets.choice", lambda cands: max(cands))
    p2 = client.post("/api/points/minigames/lucky-flip", headers=user_hdrs, json={"choice": "c2"})
    p3 = client.post("/api/points/minigames/lucky-flip", headers=user_hdrs, json={"choice": "c3"})
    assert p2.status_code == 200 and p2.json()["reward"] <= 150
    assert p3.status_code == 200 and p3.json()["reward"] <= 150

    p4 = client.post("/api/points/minigames/lucky-flip", headers=user_hdrs, json={"choice": "c4"})
    assert p4.status_code == 400
    assert p4.json()["code"] == "MINIGAME_DAILY_LIMIT"

    # Separate user to test daily_cap=300 enforcement before daily_limit=5
    _, u2_hdrs = create_invite_and_register(client, admin_hdrs, "flipcap@test.local")
    client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"lucky_flip_daily_limit": 5, "lucky_flip_daily_cap": 300}},
    )
    r1 = client.post("/api/points/minigames/lucky-flip", headers=u2_hdrs, json={"choice": "a"})
    r2 = client.post("/api/points/minigames/lucky-flip", headers=u2_hdrs, json={"choice": "b"})
    assert r1.status_code == 200 and r1.json()["reward"] == 150
    assert r2.status_code == 200 and r2.json()["reward"] == 150
    assert r2.json()["remaining_cap"] == 0

    r3 = client.post("/api/points/minigames/lucky-flip", headers=u2_hdrs, json={"choice": "c"})
    assert r3.status_code == 400
    assert r3.json()["code"] == "MINIGAME_DAILY_CAP"


def test_card_batch_hmac_void_and_concurrent_redeem(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "cardu@test.local")

    # Batch > 500 rejected
    over = client.post(
        "/api/admin/cards/batch",
        headers=admin_hdrs,
        json={"count": 501, "points_value": 100, "channel_tag": "ch"},
    )
    assert over.status_code == 422
    assert over.json()["code"] == "VALIDATION_ERROR"

    # Valid batch creates HMAC-SHA256 hash + mask only (no plaintext in DB)
    batch = client.post(
        "/api/admin/cards/batch",
        headers=admin_hdrs,
        json={"count": 2, "points_value": 250, "channel_tag": "promo", "prefix": "VIP"},
    )
    assert batch.status_code == 201
    codes = batch.json()["codes"]
    items = batch.json()["items"]
    assert len(codes) == 2

    with core_db.SessionLocal() as db:
        for idx, raw_code in enumerate(codes):
            row = db.get(Card, items[idx]["id"])
            assert row is not None
            assert row.code_hash == hash_card_code(raw_code)
            assert row.code_hash != raw_code
            assert "*" in row.code_mask
            assert raw_code not in row.code_mask

    # Void card[0]: cannot redeem voided card
    void_res = client.post(f"/api/admin/cards/{items[0]['id']}/void", headers=admin_hdrs)
    assert void_res.status_code == 200
    assert void_res.json()["status"] == "void"

    red_void = client.post("/api/points/redeem", headers=user_hdrs, json={"code": codes[0]})
    assert red_void.status_code == 400
    assert red_void.json()["code"] == "CARD_VOIDED"

    # Concurrent Barrier(8) redeem of codes[1] -> 1 success, 7 409 CARD_ALREADY_USED
    race = _barrier_requests(
        client,
        "POST",
        "/api/points/redeem",
        8,
        headers=user_hdrs,
        json_body={"code": codes[1].lower()},
    )
    statuses = [r.status_code for r in race]
    assert statuses.count(200) == 1
    assert statuses.count(409) == 7
    for r in race:
        if r.status_code == 409:
            assert r.json()["code"] == "CARD_ALREADY_USED"

    # Voiding an already-used card fails 409
    void_used = client.post(f"/api/admin/cards/{items[1]['id']}/void", headers=admin_hdrs)
    assert void_used.status_code == 409
    assert void_used.json()["code"] == "CARD_NOT_UNUSED"

    # Balance is exactly 250
    summary = client.get("/api/points/summary", headers=user_hdrs)
    assert summary.json()["balance"] == 250


def test_concurrent_points_deduction_ledger_and_admin_adjust(client: TestClient) -> None:
    admin_body, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "buyer@test.local", points=1000
    )
    uid = user_body["user"]["id"]

    # Negative admin adjust exceeding balance fails 400
    over_neg = client.post(
        f"/api/admin/users/{uid}/adjust-points",
        headers=admin_hdrs,
        json={"delta": -1500, "note": "too much"},
    )
    assert over_neg.status_code == 400
    assert over_neg.json()["code"] == "INSUFFICIENT_POINTS"

    # Find slot-1 (590 pts)
    products = client.get("/api/points/summary", headers=user_hdrs).json()["products"]
    slot_prod = next(p for p in products if p["code"] == "slot-1")
    assert slot_prod["pay_price"] == 590

    # Concurrent Barrier(8) purchase of 590-pt product with 1000 balance -> 1 win, 7 fail, balance == 410
    race = _barrier_requests(
        client,
        "POST",
        "/api/points/purchase",
        8,
        headers=user_hdrs,
        json_body={"product_id": slot_prod["id"]},
    )
    statuses = [r.status_code for r in race]
    assert statuses.count(200) == 1
    assert statuses.count(400) == 7
    for r in race:
        if r.status_code == 400:
            assert r.json()["code"] == "INSUFFICIENT_POINTS"

    # Ledger records balance_after, operator_id, operator_label; idempotency_key deduplicates
    tx_list = client.get("/api/points/transactions", headers=user_hdrs).json()["items"]
    assert len(tx_list) == 2  # seed + purchase
    purchase_tx = tx_list[0]
    assert purchase_tx["amount"] == -590
    assert purchase_tx["balance_after"] == 410
    assert purchase_tx["operator_id"] == uid
    assert "buyer@test.local" in purchase_tx["operator_label"]

    with core_db.SessionLocal() as db:
        with atomic_write_tx(db):
            tx_a = credit_points(
                db,
                uid,
                50,
                "invite_reward",
                idempotency_key="idem-test-1",
                note="first",
            )
            tx_b = credit_points(
                db,
                uid,
                50,
                "invite_reward",
                idempotency_key="idem-test-1",
                note="duplicate",
            )
            assert tx_a.id == tx_b.id
        u_row = db.get(User, uid)
        assert u_row is not None
        assert u_row.points_balance == 460

    # Admin adjust writes audit_logs + operator_id/operator_label + balance_after on ledger
    adj = client.post(
        f"/api/admin/users/{uid}/adjust-points",
        headers=admin_hdrs,
        json={"delta": 40, "note": "manual bonus"},
    )
    assert adj.status_code == 200
    assert adj.json()["balance_after"] == 500

    ledger_after = client.get("/api/points/transactions", headers=user_hdrs).json()["items"]
    adj_tx = ledger_after[0]
    assert adj_tx["tx_type"] == "admin_adjust"
    assert adj_tx["amount"] == 40
    assert adj_tx["balance_after"] == 500
    assert adj_tx["operator_id"] == admin_body["user"]["id"]
    assert "admin@test.local" in adj_tx["operator_label"]

    audits = client.get(
        "/api/admin/audit-logs?action=admin.user.adjust_points",
        headers=admin_hdrs,
    ).json()
    assert audits["total"] >= 1
    assert audits["items"][0]["operator_id"] == admin_body["user"]["id"]


def test_reserved_payment_callback_hmac_and_idempotency(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "pay@test.local")
    uid = user_body["user"]["id"]

    # mock provider disabled when DEBUG=false
    mock_res = client.post(
        "/api/payments/callback/mock",
        json={
            "order_no": "ORD1",
            "external_trade_no": "EXT1",
            "status": "paid",
            "amount_cents": 100,
        },
    )
    assert mock_res.status_code == 403
    assert mock_res.json()["code"] == "PAYMENT_MOCK_DISABLED"

    # Configure epay callback secret & create a pending Order
    client.put(
        "/api/admin/settings",
        headers=admin_hdrs,
        json={"settings": {"payment_epay_secret": "epay-secret-xyz"}},
    )
    with core_db.SessionLocal() as db:
        prod = db.scalar(select(Product).limit(1))
        assert prod is not None
        with atomic_write_tx(db):
            db.add(
                Order(
                    order_no="ORD-EPAY-001",
                    user_id=uid,
                    product_id=prod.id,
                    provider="epay",
                    amount_cents=1990,
                    points_amount=500,
                    status="pending",
                    created_at=utc_iso(),
                    updated_at=utc_iso(),
                )
            )

    canonical = "ORD-EPAY-001:TRADE-999:paid:1990"
    sig = hmac.new(b"epay-secret-xyz", canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    # Bad signature rejected
    bad = client.post(
        "/api/payments/callback/epay",
        json={
            "order_no": "ORD-EPAY-001",
            "external_trade_no": "TRADE-999",
            "status": "paid",
            "amount_cents": 1990,
            "signature": "bad",
        },
    )
    assert bad.status_code == 403
    assert bad.json()["code"] == "PAYMENT_SIGNATURE_INVALID"

    # Concurrent Barrier(4) valid callbacks credit points exactly once
    cb_race = _barrier_requests(
        client,
        "POST",
        "/api/payments/callback/epay",
        4,
        headers={},
        json_body={
            "order_no": "ORD-EPAY-001",
            "external_trade_no": "TRADE-999",
            "status": "paid",
            "amount_cents": 1990,
            "signature": sig,
        },
    )
    assert all(r.status_code == 200 for r in cb_race)
    summary = client.get("/api/points/summary", headers=user_hdrs).json()
    assert summary["balance"] == 500


def test_concurrent_activity_enroll_vip_discount_refund_and_reenroll(
    client: TestClient,
) -> None:
    _, admin_hdrs = login_admin(client)

    # Unit check: max(1, (cost * pay_bps) // 10000), 0 stays 0, 1 stays 1
    assert apply_activity_discount(0, 9000) == 0
    assert apply_activity_discount(1, 9000) == 1
    assert apply_activity_discount(105, 9500) == 99  # (105 * 9500) // 10000 = 99
    assert apply_activity_discount(105, 9000) == 94  # (105 * 9000) // 10000 = 94

    # Create custom activity with future deadline, points_cost=105, priority_cost=50
    future_dl = utc_iso(utc_now() + timedelta(hours=2))
    act_res = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "test:vip-discount",
            "channel": "yyb",
            "category": "snipe",
            "name": "VIP Discount Test Activity",
            "bind_type": "yyb_qr",
            "points_cost": 105,
            "priority_cost": 50,
            "deadline_at": future_dl,
        },
    )
    assert act_res.status_code == 201
    act_id = act_res.json()["id"]

    # Create VIP1 user with 1000 pts
    u_body, u_hdrs = create_invite_and_register(
        client, admin_hdrs, "vipenroll@test.local", points=1000
    )
    uid = u_body["user"]["id"]
    client.patch(
        f"/api/admin/users/{uid}",
        headers=admin_hdrs,
        json={"vip_level": 1, "vip_expire": utc_iso(utc_now() + timedelta(days=30))},
    )

    # Concurrent Barrier(8) enroll -> 1 win (200), 7 409 ACTIVITY_ALREADY_ENROLLED
    race = _barrier_requests(
        client,
        "POST",
        f"/api/activities/{act_id}/enroll",
        8,
        headers=u_hdrs,
        json_body={"use_priority": True},
    )
    statuses = [r.status_code for r in race]
    assert statuses.count(200) == 1
    assert statuses.count(409) == 7

    win = next(r.json() for r in race if r.status_code == 200)
    # VIP1 95% on points_cost=105 -> 99; priority_cost=50 un-discounted -> 50; total = 149
    assert win["paid_points"] == 99
    assert win["paid_priority"] == 50
    assert win["balance"] == 1000 - 149

    with core_db.SessionLocal() as db:
        proj = db.get(Project, act_id)
        assert proj is not None
        assert proj.enrolled_count == 1
        enr = db.scalar(
            select(ProjectEnrollment).where(
                ProjectEnrollment.user_id == uid,
                ProjectEnrollment.project_id == act_id,
            )
        )
        assert enr is not None
        enr_id = enr.id

    # Pre-deadline concurrent Barrier(5) cancel -> refunds 149 exactly once
    cancel_race = _barrier_requests(
        client,
        "POST",
        f"/api/activities/{act_id}/cancel",
        5,
        headers=u_hdrs,
    )
    assert all(r.status_code == 200 for r in cancel_race)
    total_refunded = sum(r.json()["refunded"] for r in cancel_race)
    assert total_refunded == 149

    # Direct idempotency check on refund_enrollment_atomic when refunded_at is already set
    with core_db.SessionLocal() as db:
        u_row = db.get(User, uid)
        assert u_row is not None
        assert u_row.points_balance == 1000
        with atomic_write_tx(db):
            again, _ = refund_enrollment_atomic(db, enr_id, u_row, project_name="test")
            assert again == 0

    # Re-enroll resets refunded_at=None, status='enrolled' so a second pre-deadline cancel refunds again
    reenroll = client.post(
        f"/api/activities/{act_id}/enroll",
        headers=u_hdrs,
        json={"use_priority": True},
    )
    assert reenroll.status_code == 200
    assert reenroll.json()["balance"] == 1000 - 149

    with core_db.SessionLocal() as db:
        enr = db.get(ProjectEnrollment, enr_id)
        assert enr is not None
        assert enr.status == "enrolled"
        assert enr.refunded_at is None

    cancel2 = client.post(f"/api/activities/{act_id}/cancel", headers=u_hdrs)
    assert cancel2.status_code == 200
    assert cancel2.json()["refunded"] == 149
    assert cancel2.json()["balance"] == 1000

    # Re-enroll, then move deadline to past -> post-deadline cancel refunds 0
    reenroll2 = client.post(
        f"/api/activities/{act_id}/enroll",
        headers=u_hdrs,
        json={"use_priority": False},
    )
    assert reenroll2.status_code == 200
    assert reenroll2.json()["balance"] == 1000 - 99

    past_dl = utc_iso(utc_now() - timedelta(minutes=5))
    client.put(
        f"/api/admin/activities/{act_id}",
        headers=admin_hdrs,
        json={"deadline_at": past_dl},
    )
    post_cancel = client.post(f"/api/activities/{act_id}/cancel", headers=u_hdrs)
    assert post_cancel.status_code == 200
    assert post_cancel.json()["enrolled"] is False
    assert post_cancel.json()["refunded"] == 0
    assert post_cancel.json()["balance"] == 1000 - 99


def test_concurrent_slots_and_vip_expiry_retention_and_delete_release(
    client: TestClient,
) -> None:
    _, admin_hdrs = login_admin(client)
    u_body, u_hdrs = create_invite_and_register(client, admin_hdrs, "slots@test.local")
    uid = u_body["user"]["id"]

    # Create a YYB endpoint so UserBoundAccount FK is valid
    ep = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "yyb",
            "name": "YYB Slot Test",
            "base_url": "http://192.168.10.20:8080",
            "integration_token": "tok-1234",
        },
    ).json()
    ep_id = ep["id"]

    # Set slot_total=1 and VIP1 (+3 slots) => effective_slots = 4
    client.patch(
        f"/api/admin/users/{uid}",
        headers=admin_hdrs,
        json={
            "slot_total": 1,
            "vip_level": 1,
            "vip_expire": utc_iso(utc_now() + timedelta(days=10)),
        },
    )

    # Concurrent Barrier(6) slot allocation against effective_slots=4 -> 4 succeed, 2 get SLOT_LIMIT_EXCEEDED
    barrier = threading.Barrier(6)

    def _alloc(idx: int) -> str:
        with core_db.SessionLocal() as db:
            barrier.wait(timeout=10)
            try:
                with atomic_write_tx(db):
                    allocate_slot_atomic(db, uid, 4)
                    db.add(
                        UserBoundAccount(
                            user_id=uid,
                            endpoint_id=ep_id,
                            channel="yyb",
                            external_ref=f"uin-{idx}",
                            nickname=f"Acc-{idx}",
                            status="active",
                            created_at=utc_iso(),
                            updated_at=utc_iso(),
                        )
                    )
                return "ok"
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = [f.result(timeout=20) for f in [pool.submit(_alloc, i) for i in range(6)]]

    assert results.count("ok") == 4
    assert results.count("SLOT_LIMIT_EXCEEDED") == 2

    # Expire VIP in DB and run expire_overdue_vips(db)
    with core_db.SessionLocal() as db:
        with atomic_write_tx(db):
            u = db.get(User, uid)
            assert u is not None
            u.vip_expire = utc_iso(utc_now() - timedelta(minutes=1))
        reset_n = expire_overdue_vips(db)
        assert reset_n == 1

        u_after = db.get(User, uid)
        assert u_after is not None
        assert u_after.vip_level == 0
        assert u_after.slot_used == 4
        assert u_after.slot_total == 1

    # All 4 bindings are retained, over_limit=True, can_bind_more=False
    me_res = client.get("/api/me/accounts", headers=u_hdrs)
    assert me_res.status_code == 200
    me_json = me_res.json()
    assert len(me_json["items"]) == 4
    assert me_json["slot_used"] == 4
    assert me_json["slot_total"] == 1
    assert me_json["slot_effective"] == 1
    assert me_json["over_limit"] is True
    assert me_json["can_bind_more"] is False

    # Attempting to start a new YYB QR bind is blocked with 403 SLOT_LIMIT_EXCEEDED
    qr_blocked = client.post(
        "/api/activities/yyb-qr/start",
        headers=u_hdrs,
        json={"endpoint_id": ep_id},
    )
    assert qr_blocked.status_code == 403
    assert qr_blocked.json()["code"] == "SLOT_LIMIT_EXCEEDED"

    # Deleting bound accounts releases slots one by one until within limit
    for item in me_json["items"][:3]:
        del_res = client.delete(f"/api/me/accounts/{item['id']}", headers=u_hdrs)
        assert del_res.status_code == 200

    me_after_del = client.get("/api/me/accounts", headers=u_hdrs).json()
    assert me_after_del["slot_used"] == 1
    assert me_after_del["over_limit"] is False
    assert me_after_del["can_bind_more"] is False

    last_del = client.delete(f"/api/me/accounts/{me_json['items'][3]['id']}", headers=u_hdrs)
    assert last_del.status_code == 200
    me_zero = client.get("/api/me/accounts", headers=u_hdrs).json()
    assert me_zero["slot_used"] == 0
    assert me_zero["can_bind_more"] is True


@pytest.mark.anyio
async def test_24x_concurrent_user_routes_queuepool_stress(app) -> None:
    pool = core_db.engine.pool
    assert isinstance(pool, QueuePool)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as ac:
            admin_login = await ac.post(
                "/api/auth/login",
                json={"email": "admin@test.local", "password": "AdminPass123!"},
            )
            admin_hdrs = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
            inv = (
                await ac.post("/api/admin/invites", headers=admin_hdrs, json={"kind": "single"})
            ).json()["code"]
            from tests.conftest import seed_email_otp

            otp = seed_email_otp("pooluser@test.local")
            reg = (
                await ac.post(
                    "/api/auth/register",
                    json={
                        "email": "pooluser@test.local",
                        "password": "Password123!",
                        "verification_code": otp,
                        "invite_code": inv,
                    },
                )
            ).json()
            user_hdrs = {"Authorization": f"Bearer {reg['access_token']}"}

            routes = [
                "/api/health",
                "/api/dashboard",
                "/api/activities",
                "/api/points/summary",
            ]
            tasks = [ac.get(routes[i % len(routes)], headers=user_hdrs) for i in range(24)]
            responses = await asyncio.gather(*tasks)
            assert len(responses) == 24
            assert all(r.status_code == 200 for r in responses)
            assert pool.checkedout() == 0
