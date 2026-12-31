"""Tests for unified VIP naming (no 进阶会员), Pro/Supreme upgrade math, and consistency."""
from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.db import utc_now
from app.models import Product, User
from app.services.vip import DEFAULT_VIP_CONFIG, parse_utc_iso
from tests.conftest import create_invite_and_register, login_admin


def test_vip_naming_no_jinjie_and_upgrade_never_downgrades(client: TestClient) -> None:
    for meta in DEFAULT_VIP_CONFIG.values():
        assert "进阶" not in meta["name"]
    assert DEFAULT_VIP_CONFIG[0]["name"] == "普通会员"
    assert DEFAULT_VIP_CONFIG[1]["name"] == "黄金会员"
    assert DEFAULT_VIP_CONFIG[2]["name"] == "至尊会员"

    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "vip_upgrade@test.local", nickname="VipTester"
    )

    with core_db.SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == "vip_upgrade@test.local"))
        assert u is not None
        u.points_balance = 50000
        pro = db.scalar(select(Product).where(Product.code == "vip-month"))
        sup = db.scalar(select(Product).where(Product.code == "vip-year"))
        assert pro is not None and sup is not None
        pro_id, sup_id = pro.id, sup.id
        db.commit()

    # 1. Buy Pro month -> vip_level=1, PRO / 黄金会员, ~ +30d
    before = utc_now()
    r_pro = client.post("/api/points/purchase", headers=user_hdrs, json={"product_id": pro_id})
    assert r_pro.status_code == 200, r_pro.text

    for url in ("/api/auth/me", "/api/points/summary", "/api/dashboard"):
        res = client.get(url, headers=user_hdrs)
        assert res.status_code == 200, res.text
        body = res.json()
        target = body["user"] if url == "/api/dashboard" else body
        assert target["vip_level"] == 1
        assert target["vip_code"] == "PRO"
        assert target["vip_level_name"] == "黄金会员"
        assert "进阶" not in str(target["vip_level_name"])
        exp = parse_utc_iso(target["vip_expire"])
        assert exp is not None
        assert (before + timedelta(days=29)) <= exp <= (before + timedelta(days=31))

    # 2. Upgrade to Supreme year -> vip_level=2, SUPREME / 至尊会员, stacked ~ +395d
    r_sup = client.post("/api/points/purchase", headers=user_hdrs, json={"product_id": sup_id})
    assert r_sup.status_code == 200, r_sup.text

    for url in ("/api/auth/me", "/api/points/summary", "/api/dashboard"):
        res = client.get(url, headers=user_hdrs)
        assert res.status_code == 200, res.text
        body = res.json()
        target = body["user"] if url == "/api/dashboard" else body
        assert target["vip_level"] == 2
        assert target["vip_code"] == "SUPREME"
        assert target["vip_level_name"] == "至尊会员"
        exp = parse_utc_iso(target["vip_expire"])
        assert exp is not None
        assert (before + timedelta(days=394)) <= exp <= (before + timedelta(days=396))

    # 3. Buying Pro again while Supreme must NOT downgrade vip_level to 1
    r_pro_again = client.post("/api/points/purchase", headers=user_hdrs, json={"product_id": pro_id})
    assert r_pro_again.status_code == 200, r_pro_again.text
    me_after = client.get("/api/auth/me", headers=user_hdrs).json()
    assert me_after["vip_level"] == 2
    assert me_after["vip_code"] == "SUPREME"
    assert me_after["vip_level_name"] == "至尊会员"
