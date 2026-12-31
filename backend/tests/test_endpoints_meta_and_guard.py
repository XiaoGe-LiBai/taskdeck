"""Tests for endpoint meta fields (note, sort_order, is_default, default_scan_channel) & delete protection."""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import login_admin


def test_endpoint_meta_default_flag_and_delete_protection(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)

    # Create two YYB endpoints; second marked as default clears default on first
    r1 = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "yyb",
            "name": "YYB Node A",
            "base_url": "http://192.168.2.50:8080",
            "default_scan_channel": "yyb",
            "note": "备用节点",
            "sort_order": 20,
            "is_default": True,
        },
    )
    assert r1.status_code == 201, r1.text
    ep1 = r1.json()
    assert ep1["lan_warning"] is True
    assert ep1["default_scan_channel"] == "yyb"
    assert ep1["note"] == "备用节点"
    assert ep1["is_default"] is True

    r2 = client.post(
        "/api/admin/endpoints",
        headers=admin_hdrs,
        json={
            "kind": "yyb",
            "name": "YYB Node B",
            "base_url": "http://192.168.2.51:8080",
            "default_scan_channel": "pcmgr",
            "note": "主力节点",
            "sort_order": 10,
            "is_default": True,
        },
    )
    assert r2.status_code == 201, r2.text
    ep2 = r2.json()
    assert ep2["is_default"] is True

    listed = client.get("/api/admin/endpoints?kind=yyb", headers=admin_hdrs).json()["items"]
    assert [e["id"] for e in listed[:2]] == [ep2["id"], ep1["id"]]
    ep1_after = next(e for e in listed if e["id"] == ep1["id"])
    assert ep1_after["is_default"] is False

    # Reference ep2 from a project -> delete must be blocked with 409 ENDPOINT_IN_USE
    act = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "ep_guard_test",
            "name": "节点删除保护测试",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": ep2["id"],
        },
    )
    assert act.status_code == 201, act.text
    aid = act.json()["id"]

    ep2_ref = client.get(f"/api/admin/endpoints/{ep2['id']}", headers=admin_hdrs).json()
    assert ep2_ref["project_ref_count"] == 1

    del_blocked = client.delete(f"/api/admin/endpoints/{ep2['id']}", headers=admin_hdrs)
    assert del_blocked.status_code == 409, del_blocked.text
    assert del_blocked.json()["code"] == "ENDPOINT_IN_USE"

    # Unreference & delete succeeds
    assert client.delete(f"/api/admin/activities/{aid}", headers=admin_hdrs).status_code == 200
    assert client.delete(f"/api/admin/endpoints/{ep2['id']}", headers=admin_hdrs).status_code == 200
    assert client.delete(f"/api/admin/endpoints/{ep1['id']}", headers=admin_hdrs).status_code == 200
