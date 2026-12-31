"""Comprehensive tests for Stage 1-4 approved features and pre-launch blind-spot fixes."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.redact import mask_external_ref, redact_obj, redact_text
from app.core.scheduler import run_online_backup, run_retention_cleanup
from app.models import (
    AuditLog,
    JobLog,
    Project,
    ProjectEnrollment,
    TaskRun,
    User,
    UserBoundAccount,
)
from tests.conftest import create_invite_and_register, login_admin


def test_redaction_helpers_and_mask_external_ref():
    raw = "Authorization: Bearer abcdef1234567890 token=secret_tok_999 cookie: sid=xyz123"
    redacted = redact_text(raw)
    assert "abcdef1234567890" not in redacted
    assert "secret_tok_999" not in redacted
    assert "xyz123" not in redacted
    assert "***" in redacted

    obj = redact_obj({"client_secret": "top_secret", "nested": {"password": "pw123", "ok": "hello"}})
    assert obj["client_secret"] == "***"
    assert obj["nested"]["password"] == "***"
    assert obj["nested"]["ok"] == "hello"

    assert mask_external_ref("1234567890") == "12***90"
    assert mask_external_ref("pcmgr:1234567890") == "pcmgr:12***90"
    assert mask_external_ref("ab") == "****"
    assert mask_external_ref("") == ""


def test_readiness_endpoint_ok(client: TestClient):
    r = client.get("/api/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["ready"] is True
    assert body["checks"]["database"] == "ok"


def test_csrf_origin_middleware_blocks_cross_origin_cookie_write_allows_bearer(client: TestClient):
    _, admin_hdrs = login_admin(client)
    reg, user_hdrs = create_invite_and_register(client, admin_hdrs, "csrf_user@example.com")
    token = reg["access_token"]
    client.cookies.set("td_access", token)
    try:
        r_bad = client.post(
            "/api/points/minigames/lucky-flip",
            headers={"Origin": "https://evil.attacker.example"},
            json={"choice": "card_1"},
        )
        assert r_bad.status_code == 403
        assert r_bad.json()["code"] == "CSRF_ORIGIN_MISMATCH"

        r_same = client.post(
            "/api/points/minigames/lucky-flip",
            headers={"Origin": "http://testserver"},
            json={"choice": "card_1"},
        )
        assert r_same.status_code == 200

        r_bearer = client.post(
            "/api/points/minigames/lucky-flip",
            headers={**user_hdrs, "Origin": "https://api-client.example"},
            json={"choice": "card_2"},
        )
        assert r_bearer.status_code in (200, 429)
    finally:
        client.cookies.clear()


def test_card_redeem_rate_limit_triggers_429(client: TestClient):
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(client, admin_hdrs, "card_rl@example.com")
    for _ in range(8):
        r = client.post("/api/points/redeem", headers=user_hdrs, json={"code": "TD-INVALID-0001"})
        assert r.status_code in (400, 404)
    r9 = client.post("/api/points/redeem", headers=user_hdrs, json={"code": "TD-INVALID-0002"})
    assert r9.status_code == 429
    assert r9.json()["code"] == "CARD_REDEEM_RATE_LIMITED"
    assert "Retry-After" in r9.headers


def test_large_points_adjust_requires_note_and_pushes_notification(client: TestClient):
    _, admin_hdrs = login_admin(client)
    reg, user_hdrs = create_invite_and_register(client, admin_hdrs, "target_adj@example.com")
    uid = reg["user"]["id"]

    r_bad = client.post(
        f"/api/admin/users/{uid}/adjust-points",
        headers=admin_hdrs,
        json={"delta": 10000, "note": "a"},
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "LARGE_ADJUST_NOTE_REQUIRED"

    r_ok = client.post(
        f"/api/admin/users/{uid}/adjust-points",
        headers=admin_hdrs,
        json={"delta": 10000, "note": "季度活动补偿发放"},
    )
    assert r_ok.status_code == 200

    notif_r = client.get("/api/notifications", headers=user_hdrs)
    assert notif_r.status_code == 200
    assert any(n["kind"] == "points" for n in notif_r.json()["items"])


def test_multi_account_unbind_activity_delete_guard_and_result_masking(client: TestClient):
    _, admin_hdrs = login_admin(client)
    u1_reg, u1_hdrs = create_invite_and_register(client, admin_hdrs, "u1_act@example.com", points=5000)
    _, u2_hdrs = create_invite_and_register(client, admin_hdrs, "u2_act@example.com")
    u1_id = u1_reg["user"]["id"]

    from app.models import ServiceEndpoint

    with core_db.SessionLocal() as db:
        u1 = db.get(User, u1_id)
        assert u1 is not None
        u1.slot_total = 3
        ep = ServiceEndpoint(
            kind="yyb",
            name="Test YYB",
            base_url="http://127.0.0.1:8000",
            enabled=True,
            status="active",
        )
        db.add(ep)
        db.flush()
        a1 = UserBoundAccount(
            user_id=u1_id, endpoint_id=ep.id, channel="yyb", meta_json='{"login_channel":"pcmgr"}',
            external_ref="10001111", nickname="号一", status="active",
        )
        a2 = UserBoundAccount(
            user_id=u1_id, endpoint_id=ep.id, channel="yyb", meta_json='{"login_channel":"pcmgr"}',
            external_ref="20002222", nickname="号二", status="active",
        )
        proj = Project(
            project_key="multi_unbind_proj",
            name="多号解绑测试活动",
            channel="yyb",
            bind_type="yyb_qr",
            points_cost=200,
            status="enabled",
        )
        db.add_all([a1, a2, proj])
        db.commit()
        a1_id, a2_id, proj_id = a1.id, a2.id, proj.id

    r_enr = client.post(
        f"/api/activities/{proj_id}/enroll",
        headers=u1_hdrs,
        json={"bound_account_id": a1_id, "bound_account_ids": [a1_id, a2_id]},
    )
    assert r_enr.status_code == 200

    r_list = client.get(f"/api/admin/activities/{proj_id}/enrollments", headers=admin_hdrs)
    assert r_list.status_code == 200
    labels = r_list.json()["items"][0]["bound_account_labels"]
    assert len(labels) == 2

    # Unbind a1 -> enrollment stays enrolled with a2 promoted
    r_del1 = client.delete(f"/api/me/accounts/{a1_id}", headers=u1_hdrs)
    assert r_del1.status_code == 200
    with core_db.SessionLocal() as db:
        enr = db.scalar(select(ProjectEnrollment).where(ProjectEnrollment.project_id == proj_id))
        assert enr is not None
        assert enr.status == "enrolled"
        assert enr.bound_account_id == a2_id

    # Unbind last account a2 -> enrollment auto-cancelled & refunded
    r_del2 = client.delete(f"/api/me/accounts/{a2_id}", headers=u1_hdrs)
    assert r_del2.status_code == 200
    with core_db.SessionLocal() as db:
        enr = db.scalar(select(ProjectEnrollment).where(ProjectEnrollment.project_id == proj_id))
        assert enr is not None
        assert enr.status == "cancelled"

    # Activity with historical enrollment cannot be physically deleted (409)
    r_del_proj = client.delete(f"/api/admin/activities/{proj_id}", headers=admin_hdrs)
    assert r_del_proj.status_code == 409
    assert r_del_proj.json()["code"] == "ACTIVITY_DELETE_PROTECTED"

    # Import result for u1 -> u1 sees full ref, u2 sees masked ref
    r_imp = client.post(
        f"/api/admin/activities/{proj_id}/results",
        headers=admin_hdrs,
        json={
            "items": [
                {
                    "user_id": u1_id,
                    "external_ref": "10001111",
                    "prize_name": "测试一等奖",
                    "reward_points": 300,
                    "idempotency_key": "res-mask-1",
                    "auto_pay": True,
                }
            ]
        },
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["paid"] == 1

    r_u1 = client.get(f"/api/activities/{proj_id}/results", headers=u1_hdrs)
    assert r_u1.status_code == 200
    assert r_u1.json()["items"][0]["external_ref"] == "10001111"

    r_u2 = client.get(f"/api/activities/{proj_id}/results", headers=u2_hdrs)
    assert r_u2.status_code == 200
    assert r_u2.json()["items"][0]["external_ref"] == "10***11"


def test_otp_password_reset_and_temp_password_expiry(client: TestClient, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "dev_otp_expose", True)

    _, admin_hdrs = login_admin(client)
    reg, _ = create_invite_and_register(client, admin_hdrs, "reset_user@example.com")
    uid = reg["user"]["id"]

    # Anti-enumeration: unknown email returns 200 neutral response without dev_code
    r_ghost = client.post(
        "/api/auth/send-email-code",
        json={"email": "nonexistent_ghost@example.com", "purpose": "reset_password"},
    )
    assert r_ghost.status_code == 200
    assert r_ghost.json().get("dev_code") is None

    # Known email receives dev_code
    r_otp = client.post(
        "/api/auth/send-email-code",
        json={"email": "reset_user@example.com", "purpose": "reset_password"},
    )
    assert r_otp.status_code == 200
    code = r_otp.json()["dev_code"]
    assert code and len(code) == 6

    # Reset password using OTP
    r_reset = client.post(
        "/api/auth/reset-password",
        json={
            "email": "reset_user@example.com",
            "verification_code": code,
            "new_password": "NewStrongPassword!2026",
        },
    )
    assert r_reset.status_code == 200

    # Login with new password works
    r_login = client.post(
        "/api/auth/login",
        json={"email": "reset_user@example.com", "password": "NewStrongPassword!2026"},
    )
    assert r_login.status_code == 200

    # Admin reset password sets must_change_password=True and 24h expiry
    r_admin_rst = client.post(
        f"/api/admin/users/{uid}/reset-password",
        headers=admin_hdrs,
    )
    assert r_admin_rst.status_code == 200
    temp_pwd = r_admin_rst.json()["temporary_password"]

    r_tmp_login = client.post(
        "/api/auth/login",
        json={"email": "reset_user@example.com", "password": temp_pwd},
    )
    assert r_tmp_login.status_code == 200
    assert r_tmp_login.json()["user"]["must_change_password"] is True
    tmp_token = r_tmp_login.json()["access_token"]

    # Change password clears must_change_password
    r_chg = client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {tmp_token}"},
        json={"current_password": temp_pwd, "new_password": "FinalStrongPassword!2026"},
    )
    assert r_chg.status_code == 200
    r_final_login = client.post(
        "/api/auth/login",
        json={"email": "reset_user@example.com", "password": "FinalStrongPassword!2026"},
    )
    assert r_final_login.status_code == 200
    assert r_final_login.json()["user"]["must_change_password"] is False

    # Expired temp password rejected with 403 TEMP_PASSWORD_EXPIRED
    r_admin_rst2 = client.post(
        f"/api/admin/users/{uid}/reset-password",
        headers=admin_hdrs,
    )
    temp_pwd2 = r_admin_rst2.json()["temporary_password"]
    with core_db.SessionLocal() as db:
        u = db.get(User, uid)
        assert u is not None
        u.temp_password_expires_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db.commit()

    r_exp = client.post(
        "/api/auth/login",
        json={"email": "reset_user@example.com", "password": temp_pwd2},
    )
    assert r_exp.status_code == 403
    assert r_exp.json()["code"] == "TEMP_PASSWORD_EXPIRED"


def test_overview_stats_check_all_retention_and_backup_restore_drill(client: TestClient):
    _, admin_hdrs = login_admin(client)

    r_stats = client.get("/api/admin/overview/stats", headers=admin_hdrs)
    assert r_stats.status_code == 200
    st = r_stats.json()
    assert "issued_7d" in st["economy"]
    assert "total_balance" in st["economy"]
    assert "db_size_mb" in st["storage"]

    r_chk = client.post("/api/admin/endpoints/check-all", headers=admin_hdrs)
    assert r_chk.status_code == 200
    assert r_chk.json()["ok"] is True

    # Retention cleanup removes old operational rows but preserves AuditLog
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    with core_db.SessionLocal() as db:
        db.add(JobLog(job_key="old_job", level="INFO", channel="system", message="old", created_at=old_ts))
        db.add(TaskRun(job_key="old_job", status="success", started_at=old_ts, finished_at=old_ts))
        db.add(AuditLog(operator_id=None, operator_label="sys", action="test.keep", target_type="sys", target_id="1", created_at=old_ts))
        db.commit()

        summary = run_retention_cleanup(db)
        assert summary["job_logs"] >= 1
        assert summary["task_runs"] >= 1

        kept_audit = db.scalar(select(AuditLog).where(AuditLog.action == "test.keep"))
        assert kept_audit is not None

    # Online hot backup + SQLite integrity restore drill
    backup_res = run_online_backup(max_keep=3)
    assert backup_res["ok"] is True
    backup_db = Path(backup_res["backup_dir"]) / "taskdeck.db"
    assert backup_db.exists()
    conn = sqlite3.connect(str(backup_db))
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"
        user_cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        assert user_cnt >= 1
    finally:
        conn.close()


def test_running_task_blocks_cancel_update_accounts_and_unbind(client: TestClient):
    from sqlalchemy.exc import IntegrityError
    from app.models import RuntimeJob, ServiceEndpoint

    _, admin_hdrs = login_admin(client)
    u1_reg, u1_hdrs = create_invite_and_register(client, admin_hdrs, "runlock1@example.com", points=5000)
    u2_reg, _ = create_invite_and_register(client, admin_hdrs, "runlock2@example.com", points=5000)
    u1_id = u1_reg["user"]["id"]
    u2_id = u2_reg["user"]["id"]

    with core_db.SessionLocal() as db:
        u1 = db.get(User, u1_id)
        assert u1 is not None
        u1.slot_total = 3
        ep1 = ServiceEndpoint(kind="yyb", name="YYB-1", base_url="http://127.0.0.1:8001", enabled=True, status="active")
        ep2 = ServiceEndpoint(kind="yyb", name="YYB-2", base_url="http://127.0.0.1:8002", enabled=True, status="active")
        db.add_all([ep1, ep2])
        db.flush()

        a1 = UserBoundAccount(
            user_id=u1_id, endpoint_id=ep1.id, channel="yyb",
            external_ref="global_uid_999", nickname="主号", status="active",
        )
        a2 = UserBoundAccount(
            user_id=u1_id, endpoint_id=ep1.id, channel="yyb",
            external_ref="global_uid_888", nickname="副号", status="active",
        )
        proj = Project(
            project_key="running_guard_proj",
            name="运行中互斥测试活动",
            channel="yyb",
            bind_type="yyb_qr",
            points_cost=100,
            status="enabled",
        )
        db.add_all([a1, a2, proj])
        db.commit()
        a1_id, a2_id, proj_id, ep2_id = a1.id, a2.id, proj.id, ep2.id

        # R-01: Global uniqueness across endpoints rejects duplicate external_ref on ep2
        dup_caught = False
        try:
            with db.begin_nested():
                db.add(
                    UserBoundAccount(
                        user_id=u2_id, endpoint_id=ep2_id, channel="yyb",
                        external_ref="global_uid_999", nickname="跨节点抢绑", status="active",
                    )
                )
                db.flush()
        except IntegrityError:
            dup_caught = True
        assert dup_caught is True

    # Enroll u1 with a1
    assert client.post(
        f"/api/activities/{proj_id}/enroll",
        headers=u1_hdrs,
        json={"bound_account_id": a1_id, "bound_account_ids": [a1_id]},
    ).status_code == 200

    # Mark RuntimeJob as running for this activity
    with core_db.SessionLocal() as db:
        rj = RuntimeJob(job_key="running_guard_proj", name="Running Job", status="running", enabled=True)
        db.add(rj)
        db.commit()
        rj_id = rj.id

    # R-02: update-accounts, cancel, and unbind are all blocked with 409 ACTIVITY_TASK_RUNNING
    r_upd = client.put(
        f"/api/activities/{proj_id}/accounts",
        headers=u1_hdrs,
        json={"bound_account_ids": [a2_id]},
    )
    assert r_upd.status_code == 409
    assert r_upd.json()["code"] == "ACTIVITY_TASK_RUNNING"

    r_can = client.post(f"/api/activities/{proj_id}/cancel", headers=u1_hdrs)
    assert r_can.status_code == 409
    assert r_can.json()["code"] == "ACTIVITY_TASK_RUNNING"

    r_unb = client.delete(f"/api/me/accounts/{a1_id}", headers=u1_hdrs)
    assert r_unb.status_code == 409
    assert r_unb.json()["code"] == "ACTIVITY_TASK_RUNNING"

    # Once job finishes (status='idle'), cancel succeeds normally
    with core_db.SessionLocal() as db:
        rj = db.get(RuntimeJob, rj_id)
        assert rj is not None
        rj.status = "idle"
        db.commit()

    r_can_ok = client.post(f"/api/activities/{proj_id}/cancel", headers=u1_hdrs)
    assert r_can_ok.status_code == 200

