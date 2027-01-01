"""Tests for per-account YYB-Go independent push & hosted jobs/runs proxy APIs."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.models import AuditLog, ServiceEndpoint, UserBoundAccount
from app.services import yyb_async
from app.services.yyb_async import YybError
from tests.conftest import create_invite_and_register, login_admin


def _seed_user_accounts(client: TestClient) -> tuple[dict, dict, int, int]:
    _, admin_hdrs = login_admin(client)
    u1, u1_hdrs = create_invite_and_register(client, admin_hdrs, "dispatch_u1@test.local")
    _, u2_hdrs = create_invite_and_register(client, admin_hdrs, "dispatch_u2@test.local")

    with core_db.SessionLocal() as db, core_db.atomic_write_tx(db):
        ep_yyb = ServiceEndpoint(
            kind="yyb",
            name="YYB-Go-Test",
            base_url="http://yyb-go:8000",
            enabled=True,
            status="active",
        )
        ep_ql = ServiceEndpoint(
            kind="qinglong",
            name="QL-Test",
            base_url="http://192.168.2.254:5700",
            enabled=True,
            status="active",
        )
        db.add_all([ep_yyb, ep_ql])
        db.flush()

        acc_yyb = UserBoundAccount(
            user_id=u1["user"]["id"],
            endpoint_id=ep_yyb.id,
            channel="yyb",
            external_ref="pcmgr:624663846",
            nickname="春茶与暮影",
            status="active",
        )
        acc_ql = UserBoundAccount(
            user_id=u1["user"]["id"],
            endpoint_id=ep_ql.id,
            channel="qinglong",
            external_ref="ql_env_1",
            nickname="青龙账号",
            status="active",
        )
        db.add_all([acc_yyb, acc_ql])
        db.flush()
        return u1_hdrs, u2_hdrs, acc_yyb.id, acc_ql.id


def test_idor_and_channel_guard_on_yyb_push_and_jobs(client: TestClient) -> None:
    u1_hdrs, u2_hdrs, acc_yyb_id, acc_ql_id = _seed_user_accounts(client)

    # User 2 CANNOT access any push/jobs/runs endpoint for User 1's account
    assert client.get(f"/api/me/accounts/{acc_yyb_id}/push", headers=u2_hdrs).status_code == 404
    assert (
        client.put(
            f"/api/me/accounts/{acc_yyb_id}/push",
            headers=u2_hdrs,
            json={"channel": "none", "token": ""},
        ).status_code
        == 404
    )
    assert client.get(f"/api/me/accounts/{acc_yyb_id}/jobs", headers=u2_hdrs).status_code == 404
    assert (
        client.put(
            f"/api/me/accounts/{acc_yyb_id}/jobs/enable",
            headers=u2_hdrs,
            json={"script_key": "a.py", "enabled": True},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/me/accounts/{acc_yyb_id}/jobs/run",
            headers=u2_hdrs,
            json={"script_key": "a.py"},
        ).status_code
        == 404
    )
    assert client.get(f"/api/me/accounts/{acc_yyb_id}/runs", headers=u2_hdrs).status_code == 404

    # Non-YYB bound account rejected with 400 UNSUPPORTED_CHANNEL
    res_ql = client.get(f"/api/me/accounts/{acc_ql_id}/push", headers=u1_hdrs)
    assert res_ql.status_code == 400
    assert res_ql.json()["code"] == "UNSUPPORTED_CHANNEL"


def test_push_config_get_put_webhook_validation_and_audit_redaction(
    client: TestClient,
    monkeypatch,
) -> None:
    u1_hdrs, _, acc_yyb_id, _ = _seed_user_accounts(client)
    calls: list[dict] = []

    async def fake_push_config(endpoint_id=None, ref=None, *, client=None):
        calls.append({"op": "get", "ref": ref})
        return {"channel": "pushplus", "token_configured": True, "topic_configured": False}

    async def fake_update_push(endpoint_id, ref, *, channel, token="", topic=None, client=None):
        calls.append({"op": "put", "ref": ref, "channel": channel, "token": token, "topic": topic})
        return {"channel": channel, "token_configured": bool(token), "topic_configured": bool(topic)}

    monkeypatch.setattr(yyb_async, "push_config", fake_push_config)
    monkeypatch.setattr(yyb_async, "update_push_config", fake_update_push)

    r_get = client.get(f"/api/me/accounts/{acc_yyb_id}/push", headers=u1_hdrs)
    assert r_get.status_code == 200
    assert r_get.json() == {"channel": "pushplus", "token_configured": True, "topic_configured": False}
    assert calls[0]["ref"] == "pcmgr:624663846"

    # Invalid webhook URL rejected
    bad_wh = client.put(
        f"/api/me/accounts/{acc_yyb_id}/push",
        headers=u1_hdrs,
        json={"channel": "webhook", "token": "ftp://bad.host/hook"},
    )
    assert bad_wh.status_code == 400
    assert bad_wh.json()["code"] == "INVALID_WEBHOOK_URL"

    secret_token = "SECRET_PUSH_TOKEN_998877"
    r_put = client.put(
        f"/api/me/accounts/{acc_yyb_id}/push",
        headers=u1_hdrs,
        json={"channel": "pushplus", "token": secret_token, "topic": "group_1"},
    )
    assert r_put.status_code == 200
    assert secret_token not in r_put.text
    assert r_put.json()["token_configured"] is True

    # Audit log records update WITHOUT raw secret token
    with core_db.SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.action == "bound_account.push.update")).all()
        assert len(logs) == 1
        assert secret_token not in (logs[0].after_summary or "")
        assert '"credential_updated": true' in (logs[0].after_summary or "")


def test_hosted_jobs_runs_log_redaction_and_graceful_errors(
    client: TestClient,
    monkeypatch,
) -> None:
    u1_hdrs, _, acc_yyb_id, _ = _seed_user_accounts(client)

    async def fake_jobs(endpoint_id, ref, *, client=None):
        assert ref == "pcmgr:624663846"
        return {
            "jobs": [
                {
                    "script_key": "wx-script/lxxf.py",
                    "name": "小米社区",
                    "schedule": "0 8 * * *",
                    "provisioned": True,
                    "enabled": True,
                    "running": False,
                    "ql_cron_id": 101,
                    "last_execution_at": 1700000000,
                    "last_running_time": 12,
                }
            ]
        }

    async def fake_enable(endpoint_id, ref, script_key, enabled, *, client=None):
        return {"enabled": enabled, "provisioned": True, "ql_cron_id": 101}

    async def fake_run(endpoint_id, ref, script_key, *, client=None):
        return {"started": True, "script_key": script_key, "name": "小米社区", "ql_cron_id": 101, "submitted_at": 1700000100}

    async def fake_runs(endpoint_id, ref, *, client=None):
        return {
            "runs": [
                {
                    "script_key": "wx-script/lxxf.py",
                    "name": "小米社区",
                    "ql_cron_id": 101,
                    "log_key": "2027-01-01/lxxf.log",
                    "started_at": 1700000100,
                    "size": 2048,
                    "running": False,
                    "status": "success",
                }
            ]
        }

    async def fake_job_log(endpoint_id, ref, script_key, *, client=None):
        return {"script_key": script_key, "log": "OK TOKEN=super_secret_12345 " + ("x" * 70_000)}

    async def fake_run_log(endpoint_id, ref, log_key, script_key="", *, client=None):
        return {"script_key": script_key, "log_key": log_key, "log": "Authorization: Bearer abcdef1234567890 done"}

    monkeypatch.setattr(yyb_async, "hosted_jobs", fake_jobs)
    monkeypatch.setattr(yyb_async, "enable_hosted_job", fake_enable)
    monkeypatch.setattr(yyb_async, "run_hosted_job", fake_run)
    monkeypatch.setattr(yyb_async, "hosted_runs", fake_runs)
    monkeypatch.setattr(yyb_async, "hosted_job_log", fake_job_log)
    monkeypatch.setattr(yyb_async, "hosted_run_log", fake_run_log)

    j_res = client.get(f"/api/me/accounts/{acc_yyb_id}/jobs", headers=u1_hdrs)
    assert j_res.status_code == 200
    assert j_res.json()["count"] == 1
    assert j_res.json()["items"][0]["script_key"] == "wx-script/lxxf.py"

    t_res = client.put(
        f"/api/me/accounts/{acc_yyb_id}/jobs/enable",
        headers=u1_hdrs,
        json={"script_key": "wx-script/lxxf.py", "enabled": False},
    )
    assert t_res.status_code == 200
    assert t_res.json()["enabled"] is False

    r_res = client.post(
        f"/api/me/accounts/{acc_yyb_id}/jobs/run",
        headers=u1_hdrs,
        json={"script_key": "wx-script/lxxf.py"},
    )
    assert r_res.status_code == 200
    assert r_res.json()["started"] is True

    runs_res = client.get(f"/api/me/accounts/{acc_yyb_id}/runs", headers=u1_hdrs)
    assert runs_res.status_code == 200
    assert runs_res.json()["count"] == 1

    # Job log: truncated to 64KB + secrets redacted
    jlog = client.get(
        f"/api/me/accounts/{acc_yyb_id}/jobs/log",
        params={"script_key": "wx-script/lxxf.py"},
        headers=u1_hdrs,
    )
    assert jlog.status_code == 200
    assert jlog.json()["truncated"] is True
    assert "super_secret_12345" not in jlog.json()["log"]

    # Run log: Bearer token redacted
    rlog = client.post(
        f"/api/me/accounts/{acc_yyb_id}/runs/log",
        headers=u1_hdrs,
        json={"log_key": "2027-01-01/lxxf.log", "script_key": "wx-script/lxxf.py"},
    )
    assert rlog.status_code == 200
    assert "abcdef1234567890" not in rlog.json()["log"]

    # Graceful error mapping when YYB container has no QingLong configured
    async def fake_ql_missing(endpoint_id, ref, *, client=None):
        raise YybError("面板 OpenAPI 未配置", code="YYB_API_ERROR", status_code=502, mark_degraded=False)

    monkeypatch.setattr(yyb_async, "hosted_jobs", fake_ql_missing)
    err_res = client.get(f"/api/me/accounts/{acc_yyb_id}/jobs", headers=u1_hdrs)
    assert err_res.status_code == 503
    assert err_res.json()["code"] == "YYB_QINGLONG_NOT_CONFIGURED"
