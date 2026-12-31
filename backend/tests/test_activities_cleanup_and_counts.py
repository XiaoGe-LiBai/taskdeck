"""Tests for activities cleanup (remove xiaocan/custom), live enrolled_count, bulk ops & guards."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core import db as core_db
from app.core.db import utc_iso
from app.models import Project, ServiceEndpoint, User
from tests.conftest import create_invite_and_register, login_admin


def _ensure_endpoint(kind: str, name: str, base_url: str) -> int:
    with core_db.SessionLocal() as db:
        ep = db.scalar(select(ServiceEndpoint).where(ServiceEndpoint.name == name))
        if ep:
            return ep.id
        now_ts = utc_iso()
        ep = ServiceEndpoint(
            kind=kind,
            name=name,
            base_url=base_url,
            lan_warning=True,
            enabled=True,
            status="standby",
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(ep)
        db.commit()
        db.refresh(ep)
        return ep.id


def test_deprecated_channels_rejected(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    for bad in ("xiaocan", "custom"):
        resp = client.post(
            "/api/admin/activities",
            headers=admin_hdrs,
            json={
                "project_key": f"bad_{bad}",
                "name": f"Bad {bad}",
                "channel": bad,
                "bind_type": "env",
            },
        )
        assert resp.status_code == 422, f"{bad} should be rejected with 422, got {resp.text}"


def test_endpoint_kind_mismatch_rejected(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    yyb_id = _ensure_endpoint("yyb", "test-yyb-node", "http://127.0.0.1:9911")
    ql_id = _ensure_endpoint("qinglong", "test-ql-node", "http://127.0.0.1:9922")

    # YYB activity pointing to QL endpoint -> 400
    r1 = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "mismatch_yyb",
            "name": "Mismatch YYB",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": ql_id,
        },
    )
    assert r1.status_code == 400, r1.text

    # QL activity pointing to YYB endpoint -> 400
    r2 = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "mismatch_ql",
            "name": "Mismatch QL",
            "channel": "qinglong",
            "bind_type": "env",
            "endpoint_id": yyb_id,
        },
    )
    assert r2.status_code == 400, r2.text

    # Valid YYB activity with yyb primary + ql sync node -> 201 and bind_type normalized to yyb_qr
    r3 = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "valid_yyb_sync",
            "name": "安踏测试活动",
            "channel": "yyb",
            "bind_type": "env",  # backend forces yyb_qr for channel=yyb
            "endpoint_id": yyb_id,
            "ql_endpoint_id": ql_id,
            "ql_sync_mode": "env",
            "env_name": "antacny_test_wxid",
            "reward_hint": "999足金小金羊",
            "schedule_hint": "DAILY 08:30 / 08:57,18:57",
            "points_cost": 0,
            "priority_cost": 100,
        },
    )
    assert r3.status_code == 201, r3.text
    data = r3.json()
    assert data["bind_type"] == "yyb_qr"
    assert data["ql_sync_mode"] == "env"
    assert data["reward_hint"] == "999足金小金羊"
    assert data["schedule_hint"] == "DAILY 08:30 / 08:57,18:57"

    # Valid QingLong config.sh activity
    r4 = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "valid_ql_config",
            "name": "青龙 config 测试",
            "channel": "qinglong",
            "bind_type": "config",
            "endpoint_id": ql_id,
            "env_name": "CONFIG_TEST_VAR",
        },
    )
    assert r4.status_code == 201, r4.text
    assert r4.json()["bind_type"] == "config"
    assert r4.json()["ql_sync_mode"] == "config"


def test_live_enrolled_count_priority_sort_delete_guard_and_bulk_status(
    client: TestClient,
) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(
        client, admin_hdrs, "act_tester@test.local", nickname="ActTester"
    )
    ql_id = _ensure_endpoint("qinglong", "test-ql-live-node", "http://127.0.0.1:9933")

    # qinglong/direct must be rejected now (422 from schema literal removal)
    bad_direct = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "bad_ql_direct",
            "name": "不允许直跑",
            "channel": "qinglong",
            "bind_type": "direct",
            "endpoint_id": ql_id,
            "env_name": "SOME_VAR",
        },
    )
    assert bad_direct.status_code == 422, bad_direct.text

    # qinglong/env without env_name must be rejected
    bad_env = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "bad_ql_no_env",
            "name": "缺少变量名",
            "channel": "qinglong",
            "bind_type": "env",
            "endpoint_id": ql_id,
            "env_name": "",
        },
    )
    assert bad_env.status_code == 400, bad_env.text
    assert bad_env.json()["code"] == "ENV_NAME_REQUIRED"

    with core_db.SessionLocal() as db:
        for u in db.scalars(select(User)).all():
            u.points_balance = 5000
        db.commit()

    created = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "live_count_test",
            "name": "实时人数测试活动",
            "channel": "qinglong",
            "bind_type": "env",
            "endpoint_id": ql_id,
            "env_name": "LIVE_COUNT_WXID",
            "reward_hint": "每日测试奖励",
            "schedule_hint": "DAILY 09:00",
            "points_cost": 0,
            "priority_cost": 100,
        },
    )
    assert created.status_code == 201, created.text
    aid = created.json()["id"]

    # Corrupt cached Project.enrolled_count to stale 99 — APIs must still return live count 0
    with core_db.SessionLocal() as db:
        db.execute(update(Project).where(Project.id == aid).values(enrolled_count=99))
        db.commit()

    def _get_count(hdrs: dict[str, str], url: str) -> int:
        res = client.get(url, headers=hdrs)
        assert res.status_code == 200, res.text
        match = next(x for x in res.json()["items"] if x["id"] == aid)
        return match["enrolled_count"]

    assert _get_count(user_hdrs, "/api/activities") == 0
    assert _get_count(admin_hdrs, "/api/admin/activities") == 0

    # Enroll user (without priority) and admin (with priority) -> sorted by priority_weight DESC
    assert (
        client.post(
            f"/api/activities/{aid}/enroll",
            headers=user_hdrs,
            json={"use_priority": False},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/activities/{aid}/enroll",
            headers=admin_hdrs,
            json={"use_priority": True},
        ).status_code
        == 200
    )

    assert _get_count(user_hdrs, "/api/activities") == 2
    assert _get_count(admin_hdrs, "/api/admin/activities") == 2

    enrolls = client.get(f"/api/admin/activities/{aid}/enrollments", headers=admin_hdrs)
    assert enrolls.status_code == 200, enrolls.text
    e_data = enrolls.json()
    assert e_data["enrolled_count"] == 2
    assert len(e_data["items"]) == 2
    assert e_data["items"][0]["priority_weight"] >= e_data["items"][1]["priority_weight"]
    assert e_data["items"][0]["priority_weight"] == 1

    # Physical delete blocked while active enrollments exist
    del_blocked = client.delete(f"/api/admin/activities/{aid}", headers=admin_hdrs)
    assert del_blocked.status_code == 409, del_blocked.text
    assert del_blocked.json()["code"] == "ACTIVITY_HAS_ENROLLMENTS"

    # Cancel both enrollments -> live count back to 0
    assert client.post(f"/api/activities/{aid}/cancel", headers=user_hdrs).status_code == 200
    assert client.post(f"/api/activities/{aid}/cancel", headers=admin_hdrs).status_code == 200
    assert _get_count(user_hdrs, "/api/activities") == 0
    assert _get_count(admin_hdrs, "/api/admin/activities") == 0

    # Bulk disable & enable
    bulk_off = client.post(
        "/api/admin/activities/bulk-status",
        headers=admin_hdrs,
        json={"activity_ids": [aid], "status": "disabled"},
    )
    assert bulk_off.status_code == 200, bulk_off.text
    bulk_on = client.post(
        "/api/admin/activities/bulk-status",
        headers=admin_hdrs,
        json={"activity_ids": [aid], "status": "enabled"},
    )
    assert bulk_on.status_code == 200, bulk_on.text

    # Historical enrollment protects activity from physical deletion (409 -> disable instead)
    del_hist = client.delete(f"/api/admin/activities/{aid}", headers=admin_hdrs)
    assert del_hist.status_code == 409, del_hist.text
    assert del_hist.json()["code"] == "ACTIVITY_DELETE_PROTECTED"

    # A brand-new activity with zero enrollment/result history can still be deleted (200)
    fresh = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "fresh_deletable_act",
            "name": "可删除新活动",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "points_cost": 0,
            "priority_cost": 0,
            "status": "enabled",
        },
    )
    assert fresh.status_code == 201, fresh.text
    fresh_id = fresh.json()["id"]
    del_ok = client.delete(f"/api/admin/activities/{fresh_id}", headers=admin_hdrs)
    assert del_ok.status_code == 200, del_ok.text
