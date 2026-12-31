"""Tests for products single source of truth (target_vip_level, pricing, unpublish, delete protection)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import create_invite_and_register, login_admin


def test_products_ssot_price_days_level_unpublish_and_delete_protection(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "ssot_buyer@test.local", nickname="SSOTBuyer", points=20000
    )

    # 1. Admin lists products and finds vip-year
    prods = client.get("/api/admin/products", headers=admin_hdrs).json()["items"]
    vip_year = next(p for p in prods if p["code"] == "vip-year")
    assert vip_year["target_vip_level"] == 2

    # 2. Protected built-in product CANNOT be physically deleted
    del_res = client.delete(f"/api/admin/products/{vip_year['id']}", headers=admin_hdrs)
    assert del_res.status_code == 409
    assert del_res.json()["code"] == "PRODUCT_DELETE_PROTECTED"

    # 3. Admin edits vip-year price to 12000 and grant_value to 180 while keeping target_vip_level=2
    upd = client.put(
        f"/api/admin/products/{vip_year['id']}",
        headers=admin_hdrs,
        json={"points_price": 12000, "grant_value": 180, "target_vip_level": 2},
    )
    assert upd.status_code == 200

    # 4. GET /api/products immediately reflects updated price & days & target_vip_level
    pub_prods = client.get("/api/products", headers=user_hdrs).json()
    pub_year = next(p for p in pub_prods if p["code"] == "vip-year")
    assert pub_year["pay_price"] == 12000
    assert pub_year["grant_value"] == 180
    assert pub_year["target_vip_level"] == 2

    # 5. Purchase charges 12000 and grants vip_level=2 (despite grant_value=180)
    buy = client.post(
        "/api/points/purchase",
        headers=user_hdrs,
        json={"product_id": vip_year["id"]},
    )
    assert buy.status_code == 200
    assert buy.json()["paid"] == 12000
    assert buy.json()["balance"] == 8000
    assert buy.json()["vip_level"] == 2

    # 6. Admin disables slot-1 -> hidden from /api/products and purchase blocked (404)
    slot1 = next(p for p in prods if p["code"] == "slot-1")
    client.put(
        f"/api/admin/products/{slot1['id']}",
        headers=admin_hdrs,
        json={"status": "disabled"},
    )
    pub_after = client.get("/api/products", headers=user_hdrs).json()
    assert all(p["code"] != "slot-1" for p in pub_after)

    buy_disabled = client.post(
        "/api/points/purchase",
        headers=user_hdrs,
        json={"product_id": slot1["id"]},
    )
    assert buy_disabled.status_code == 404
