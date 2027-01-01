"""Regression tests for task-mode P0/P1/P2 audit fixes."""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.activities import _match_panel_task
from app.core import db as core_db
from app.models import ServiceEndpoint, TaskRun, UserBoundAccount
from app.services import daidai_async, qinglong_async
from tests.conftest import create_invite_and_register, login_admin


def test_protected_task_vars_rejected_on_create_and_overrides(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)
    with core_db.SessionLocal() as db, core_db.atomic_write_tx(db):
        yyb_ep = ServiceEndpoint(
            kind="yyb",
            name="YYB Node",
            base_url="http://yyb-go:8000",
            enabled=True,
            status="active",
        )
        ql_ep = ServiceEndpoint(
            kind="qinglong",
            name="QL Node",
            base_url="http://192.168.2.254:5700",
            enabled=True,
            status="active",
        )
        db.add_all([yyb_ep, ql_ep])
        db.flush()
        yyb_id, ql_id = yyb_ep.id, ql_ep.id

    for bad_var in ("YYB_API_KEY", "YYB_PROTOCOL_TOKEN", "TTOCR_APPKEY", "MI_COMMUNITY_NOTIFY", "DAIDAI_TOKEN"):
        res = client.post(
            "/api/admin/activities",
            headers=admin_hdrs,
            json={
                "project_key": f"bad_{bad_var.lower()}",
                "name": f"Bad {bad_var}",
                "channel": "yyb",
                "bind_type": "yyb_qr",
                "endpoint_id": yyb_id,
                "ql_endpoint_id": ql_id,
                "ql_sync_mode": "task",
                "env_name": "task demo.py",
                "inject_var_name": bad_var,
            },
        )
        assert res.status_code == 400
        assert res.json()["code"] == "PROTECTED_VAR_NAME"

    # Also rejected in task_env_overrides
    res_ov = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "bad_override",
            "name": "Bad Override",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": ql_id,
            "ql_sync_mode": "task",
            "env_name": "task demo.py",
            "inject_var_name": "YYB_SERVER",
            "task_env_overrides": "FOO=bar\nDAIDAI_API_BASE=http://evil",
        },
    )
    assert res_ov.status_code == 400
    assert res_ov.json()["code"] == "PROTECTED_VAR_NAME"


def test_task_mode_enroll_cancel_overrides_zero_shadow_and_manual_run(
    client: TestClient,
    monkeypatch,
) -> None:
    _, admin_hdrs = login_admin(client)
    user_body, user_hdrs = create_invite_and_register(client, admin_hdrs, "task_fix_u1@test.local")
    user_id = user_body["user"]["id"]

    with core_db.SessionLocal() as db, core_db.atomic_write_tx(db):
        yyb_ep = ServiceEndpoint(
            kind="yyb",
            name="YYB Node",
            base_url="http://yyb-go:8000",
            enabled=True,
            status="active",
        )
        dd_ep = ServiceEndpoint(
            kind="daidai",
            name="Daidai Node",
            base_url="http://192.168.2.254:5701",
            enabled=True,
            status="active",
        )
        db.add_all([yyb_ep, dd_ep])
        db.flush()
        yyb_id, dd_id = yyb_ep.id, dd_ep.id

        acc1 = UserBoundAccount(
            user_id=user_id,
            endpoint_id=yyb_id,
            channel="yyb",
            external_ref="pcmgr:U1001",
            nickname="测试号1",
            status="active",
        )
        acc2 = UserBoundAccount(
            user_id=user_id,
            endpoint_id=yyb_id,
            channel="yyb",
            external_ref="pcmgr:U1002",
            nickname="测试号2",
            status="active",
        )
        db.add_all([acc1, acc2])
        db.flush()
        acc1_id, acc2_id = acc1.id, acc2.id

    act_res = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "task_mode_e2e",
            "name": "任务模式全链路",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": dd_id,
            "ql_sync_mode": "task",
            "env_name": "task demo/lxxf.py",
            "inject_var_name": "YYB_SERVER",
            "inject_format": "server_lines",
            "task_env_overrides": "EXTRA_FLAG=yes\nYYB_API_KEY=should_be_blocked_at_runtime",
            "pre_run_command": "echo PRE_RUN",
        },
    )
    # Wait: task_env_overrides with YYB_API_KEY is rejected at API validation!
    assert act_res.status_code == 400

    act_res = client.post(
        "/api/admin/activities",
        headers=admin_hdrs,
        json={
            "project_key": "task_mode_e2e",
            "name": "任务模式全链路",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": dd_id,
            "ql_sync_mode": "task",
            "env_name": "task demo/lxxf.py",
            "inject_var_name": "YYB_SERVER",
            "inject_format": "server_lines",
            "task_env_overrides": "EXTRA_FLAG=yes",
            "pre_run_command": "echo PRE_RUN",
        },
    )
    assert act_res.status_code == 201, act_res.text
    act_id = act_res.json()["id"]

    writes: list[dict[str, Any]] = []
    runs: list[int] = []

    async def fake_list_tasks(endpoint_id, *, keyword=None, client=None):
        return [{"id": 77, "name": "Demo", "command": "task demo/lxxf.py", "task_before": None}]

    async def fake_apply_task(endpoint_id, task_row, *, task_before=None, task_after=None, client=None):
        writes.append({"task_id": task_row["id"], "task_before": task_before, "task_after": task_after})
        return {"id": task_row["id"], "task_before": task_before}

    async def fake_run_task(endpoint_id, task_id, *, client=None):
        runs.append(int(task_id))
        return {"ok": True}

    monkeypatch.setattr(daidai_async, "list_tasks", fake_list_tasks)
    monkeypatch.setattr(daidai_async, "apply_task_command_isolation", fake_apply_task)
    monkeypatch.setattr(daidai_async, "run_task", fake_run_task)

    # 1) Enroll with ONLY acc1 -> MUST trigger sync immediately (P0-1 fix) with 1 account + EXTRA_FLAG (P1-1 fix)
    enr = client.post(
        f"/api/activities/{act_id}/enroll",
        headers=user_hdrs,
        json={"bound_account_ids": [acc1_id]},
    )
    assert enr.status_code == 200, enr.text
    assert enr.json()["ql_sync_status"] == "synced"
    assert len(writes) == 1
    tb1 = writes[0]["task_before"]
    assert "export YYB_SERVER=" in tb1
    assert "yyb-go:8000@pcmgr:U1001" in tb1
    assert "U1002" not in tb1
    assert "export EXTRA_FLAG=yes" in tb1
    assert "echo PRE_RUN" in tb1

    # 2) Admin manual run triggers sync + run_task + records TaskRun (P1-4 fix)
    run_res = client.post(f"/api/admin/activities/{act_id}/run-task", headers=admin_hdrs)
    assert run_res.status_code == 200, run_res.text
    run_body = run_res.json()
    assert run_body["ok"] is True
    assert run_body["panel_task_id"] == 77
    assert runs == [77]
    with core_db.SessionLocal() as db:
        tr = db.get(TaskRun, run_body["run_id"])
        assert tr is not None
        assert tr.job_key == "activity:task_mode_e2e"
        assert tr.status == "success"
        assert "export YYB_SERVER=" in tr.output_excerpt

    # 3) Cancel enrollment -> MUST trigger sync and explicitly shadow YYB_SERVER='' (P0-1 + P0-2 fix)
    canc = client.post(f"/api/activities/{act_id}/cancel", headers=user_hdrs)
    assert canc.status_code == 200, canc.text
    assert canc.json()["ql_sync_status"] == "synced"
    last_tb = writes[-1]["task_before"]
    assert "export YYB_SERVER=''" in last_tb
    assert "U1001" not in last_tb


def test_match_panel_task_rejects_ambiguous_basename() -> None:
    tasks = [
        {"id": 1, "command": "task repo_a/sign.py"},
        {"id": 2, "command": "task repo_b/sign.py"},
        {"id": 3, "command": "task repo_c/my_sign.py"},
    ]
    # Ambiguous basename `sign.py` must NOT guess arbitrarily
    assert _match_panel_task(tasks, "task sign.py") is None
    # Exact path matches cleanly
    assert _match_panel_task(tasks, "task repo_b/sign.py")["id"] == 2
    # Unique basename `my_sign.py` matches cleanly
    assert _match_panel_task(tasks, "task my_sign.py")["id"] == 3
    # Non-matching substring `sign.py` must NOT match `my_sign.py`
    assert _match_panel_task([tasks[2]], "task sign.py") is None
