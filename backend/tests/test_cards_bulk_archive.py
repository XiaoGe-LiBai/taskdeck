"""Tests for card archive/hide, batch summaries, server mask search, redemption info, and bulk delete protection."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import create_invite_and_register, login_admin


def test_cards_bulk_archive_batch_summary_and_delete_protection(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "card_redeemer@test.local", nickname="Redeemer"
    )

    # 1. Batch generate 3 cards
    batch = client.post(
        "/api/admin/cards/batch",
        headers=admin_hdrs,
        json={"count": 3, "points_value": 500, "prefix": "BK", "channel_tag": ""},
    )
    assert batch.status_code == 201
    b_data = batch.json()
    assert b_data["channel_tag"] == "default"
    assert b_data["created_at"]
    assert b_data["creator_label"]
    batch_id = b_data["batch_id"]
    c0, c1, c2 = b_data["codes"]
    id0, id1, id2 = [item["id"] for item in b_data["items"]]

    # 2. User redeems first card
    red = client.post("/api/points/redeem", headers=user_hdrs, json={"code": c0})
    assert red.status_code == 200
    assert red.json()["balance"] == 500

    # 3. Admin lists cards -> enrichment shows redeemer & balance_after
    listed = client.get(f"/api/admin/cards?batch_id={batch_id}", headers=admin_hdrs).json()
    assert listed["total"] == 3
    used_item = next(i for i in listed["items"] if i["id"] == id0)
    assert used_item["status"] == "used"
    assert used_item["used_user_email"] == "card_redeemer@test.local"
    assert used_item["used_user_nickname"] == "Redeemer"
    assert used_item["used_balance_after"] == 500

    # 4. Server-side mask search
    q_mask = used_item["code_mask"][:6]
    searched = client.get(f"/api/admin/cards?q={q_mask}", headers=admin_hdrs).json()
    assert searched["total"] >= 1

    # 5. Batch summary
    batches = client.get("/api/admin/cards/batches", headers=admin_hdrs).json()["items"]
    summary = next(b for b in batches if b["batch_id"] == batch_id)
    assert summary["total_count"] == 3
    assert summary["used_count"] == 1
    assert summary["unused_count"] == 2

    # 6. Bulk void on all 3 -> voids only 2 unused, skips 1 used
    bv = client.post(
        "/api/admin/cards/bulk",
        headers=admin_hdrs,
        json={"action": "void", "batch_id": batch_id},
    )
    assert bv.status_code == 200
    assert bv.json()["affected"] == 2
    assert bv.json()["skipped"] == 1

    # 7. Archive id1 -> hidden from default active list, visible in archived list
    ba = client.post(
        "/api/admin/cards/bulk",
        headers=admin_hdrs,
        json={"action": "archive", "card_ids": [id1]},
    )
    assert ba.status_code == 200
    assert ba.json()["affected"] == 1

    active_list = client.get(f"/api/admin/cards?batch_id={batch_id}", headers=admin_hdrs).json()
    assert active_list["total"] == 2
    arch_list = client.get(
        f"/api/admin/cards?batch_id={batch_id}&archived=archived", headers=admin_hdrs
    ).json()
    assert arch_list["total"] == 1
    assert arch_list["items"][0]["id"] == id1

    # 8. Unarchive id1
    bu = client.post(
        "/api/admin/cards/bulk",
        headers=admin_hdrs,
        json={"action": "unarchive", "card_ids": [id1]},
    )
    assert bu.status_code == 200
    assert bu.json()["affected"] == 1

    # 9. Bulk delete whole batch -> deletes ONLY 2 void cards, skips 1 used card!
    bd = client.post(
        "/api/admin/cards/bulk",
        headers=admin_hdrs,
        json={"action": "delete", "batch_id": batch_id},
    )
    assert bd.status_code == 200
    assert bd.json()["affected"] == 2
    assert bd.json()["skipped"] == 1

    after_del = client.get(f"/api/admin/cards?batch_id={batch_id}", headers=admin_hdrs).json()
    assert after_del["total"] == 1
    assert after_del["items"][0]["id"] == id0
    assert after_del["items"][0]["status"] == "used"
