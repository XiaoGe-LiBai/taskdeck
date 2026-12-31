"""Tests for Daidai Panel (呆呆面板) endpoint CRUD, auth priority, check, and env sync."""
from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from app.services import daidai_async
from tests.conftest import login_admin


def test_daidai_endpoint_crud_and_activity_pairing(client: TestClient) -> None:
    login_admin(client)
    dd = client.post(
        "/api/admin/endpoints",
        json={
            "kind": "daidai",
            "name": "呆呆主面板",
            "base_url": "http://192.168.2.254:5701",
            "client_id": "app_key_demo",
            "client_secret": "app_secret_demo",
        },
    )
    assert dd.status_code in (200, 201), dd.text
    dd_data = dd.json()
    assert dd_data["kind"] == "daidai"
    assert dd_data["has_client_id"] is True
    assert dd_data["has_client_secret"] is True
    dd_id = dd_data["id"]

    # Filter list by kind=daidai
    listed = client.get("/api/admin/endpoints?kind=daidai")
    assert listed.status_code == 200
    assert any(item["id"] == dd_id for item in listed.json()["items"])

    # YYB activity can pair with a daidai sync panel endpoint
    yyb = client.post(
        "/api/admin/endpoints",
        json={"kind": "yyb", "name": "YYB-DD", "base_url": "http://127.0.0.1:8000"},
    )
    assert yyb.status_code in (200, 201), yyb.text
    yyb_id = yyb.json()["id"]

    act = client.post(
        "/api/admin/activities",
        json={
            "project_key": "daidai_sync_demo",
            "name": "呆呆同步活动",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": dd_id,
            "ql_sync_mode": "env",
            "env_name": "antacny_wxid",
        },
    )
    assert act.status_code == 201, act.text
    assert act.json()["ql_endpoint_id"] == dd_id


def test_daidai_async_check_and_upsert_env_mock(client: TestClient) -> None:
    import asyncio

    login_admin(client)
    dd = client.post(
        "/api/admin/endpoints",
        json={
            "kind": "daidai",
            "name": "Mock呆呆",
            "base_url": "http://127.0.0.1:5701",
            "client_id": "ak",
            "client_secret": "sk",
        },
    )
    assert dd.status_code in (200, 201), dd.text
    dd_id = dd.json()["id"]
    daidai_async.invalidate_endpoint_cache(dd_id)

    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "4.1.2"})
        if request.url.path == "/api/open-api/token":
            return httpx.Response(200, json={"data": {"access_token": "tok_123", "expires_in": 3600}})
        if request.url.path == "/api/envs" and request.method == "GET":
            return httpx.Response(200, json={"data": [], "total": 12})
        if request.url.path == "/api/tasks" and request.method == "GET":
            return httpx.Response(200, json={"data": [], "total": 5})
        if request.url.path == "/api/envs/by-name" and request.method == "PUT":
            return httpx.Response(200, json={"message": "更新成功", "created": False})
        return httpx.Response(404, json={"error": "not found"})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            outcome = await daidai_async.check_endpoint(dd_id, client=mock_client, persist_state=False)
            assert outcome.ok is True
            assert outcome.status == "active"
            assert outcome.envs_count == 12
            assert outcome.crons_count == 5
            assert "4.1.2" in outcome.message

            ok, msg = await daidai_async.sync_env_exact(
                dd_id,
                "antacny_wxid",
                "pcmgr:624663846@pcmgr:385344680",
                comment="安踏活动",
                client=mock_client,
            )
            assert ok is True
            assert "呆呆面板" in msg

    asyncio.run(_run())
    assert ("PUT", "/api/envs/by-name") in seen


def test_daidai_check_reports_missing_tasks_scope(client: TestClient) -> None:
    import asyncio

    login_admin(client)
    dd = client.post(
        "/api/admin/endpoints",
        json={
            "kind": "daidai",
            "name": "受限呆呆",
            "base_url": "http://127.0.0.1:5702",
            "client_id": "ak_limited",
            "client_secret": "sk_limited",
        },
    )
    assert dd.status_code in (200, 201), dd.text
    dd_id = dd.json()["id"]
    daidai_async.invalidate_endpoint_cache(dd_id)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "4.1.2"})
        if request.url.path == "/api/open-api/token":
            return httpx.Response(200, json={"data": {"access_token": "tok_lim", "expires_in": 3600}})
        if request.url.path == "/api/envs":
            return httpx.Response(200, json={"data": [], "total": 3})
        if request.url.path == "/api/tasks":
            return httpx.Response(403, json={"error": "应用无权访问此资源"})
        return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            outcome = await daidai_async.check_endpoint(dd_id, client=mock_client, persist_state=False)
            assert outcome.ok is False
            assert outcome.status == "degraded"
            assert outcome.envs_count == 3
            assert outcome.crons_count is None
            assert "tasks" in outcome.message

    asyncio.run(_run())


def test_direct_task_write_daidai_and_qinglong(client: TestClient) -> None:
    import asyncio
    import json

    from app.api.activities import _sync_project_aggregated_to_ql
    from app.core import db as core_db
    from app.models import ProjectEnrollment, User, UserBoundAccount
    from app.services import qinglong_async

    login_admin(client)
    yyb = client.post(
        "/api/admin/endpoints",
        json={"kind": "yyb", "name": "YYB-Task", "base_url": "http://127.0.0.1:8000"},
    )
    yyb_id = yyb.json()["id"]
    dd = client.post(
        "/api/admin/endpoints",
        json={
            "kind": "daidai",
            "name": "DD-Task",
            "base_url": "http://127.0.0.1:5703",
            "client_id": "ak_t",
            "client_secret": "sk_t",
        },
    )
    dd_id = dd.json()["id"]
    daidai_async.invalidate_endpoint_cache(dd_id)

    ql = client.post(
        "/api/admin/endpoints",
        json={
            "kind": "qinglong",
            "name": "QL-Task",
            "base_url": "http://127.0.0.1:5700",
            "client_id": "ql_ak",
            "client_secret": "ql_sk",
        },
    )
    ql_id = ql.json()["id"]
    qinglong_async.invalidate_endpoint_cache(ql_id)

    act_dd = client.post(
        "/api/admin/activities",
        json={
            "project_key": "xiaomi_dd_task",
            "name": "小米呆呆直写",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": dd_id,
            "ql_sync_mode": "task",
            "env_name": "task lcmovie_YYB-GO-Script-i_main/wx-script/xiaomi.py",
            "inject_var_name": "YYB_SERVER",
            "inject_format": "at",
        },
    )
    assert act_dd.status_code == 201, act_dd.text
    dd_proj_id = act_dd.json()["id"]

    act_ql = client.post(
        "/api/admin/activities",
        json={
            "project_key": "xiaomi_ql_task",
            "name": "小米青龙直写",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_id,
            "ql_endpoint_id": ql_id,
            "ql_sync_mode": "task",
            "env_name": "task lcmovie_YYB-GO-Script-i_main/wx-script/xiaomi.py",
            "inject_var_name": "YYB_SERVER",
            "inject_format": "at",
        },
    )
    assert act_ql.status_code == 201, act_ql.text
    ql_proj_id = act_ql.json()["id"]

    with core_db.SessionLocal() as db:
        admin_user = db.query(User).filter(User.role == "admin").first()
        assert admin_user is not None
        acc1 = UserBoundAccount(
            user_id=admin_user.id,
            channel="yyb",
            endpoint_id=yyb_id,
            external_ref="pcmgr:111",
            nickname="号1",
            status="active",
        )
        acc2 = UserBoundAccount(
            user_id=admin_user.id,
            channel="yyb",
            endpoint_id=yyb_id,
            external_ref="pcmgr:222",
            nickname="号2",
            status="active",
        )
        db.add_all([acc1, acc2])
        db.flush()
        for pid in (dd_proj_id, ql_proj_id):
            db.add(
                ProjectEnrollment(
                    user_id=admin_user.id,
                    project_id=pid,
                    bound_account_id=acc1.id,
                    status="enrolled",
                    preferences_json=json.dumps({"bound_account_ids": [acc1.id, acc2.id]}),
                )
            )
        db.commit()

    dd_puts: list[dict] = []
    ql_puts: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "127.0.0.1:5703" in url:
            if request.url.path == "/api/open-api/token":
                return httpx.Response(200, json={"data": {"access_token": "dd_tok", "expires_in": 3600}})
            if request.url.path == "/api/tasks" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": 42,
                                "name": "小米社区任务",
                                "command": "task lcmovie_YYB-GO-Script-i_main/wx-script/xiaomi.py",
                            }
                        ]
                    },
                )
            if request.url.path == "/api/tasks/42" and request.method == "PUT":
                body = json.loads(request.content.decode())
                dd_puts.append(body)
                return httpx.Response(200, json={"message": "task updated", "data": {"id": 42, **body}})
        if "127.0.0.1:5700" in url:
            if request.url.path == "/open/auth/token":
                return httpx.Response(200, json={"code": 200, "data": {"token": "ql_tok", "expiration": 9999999999}})
            if request.url.path == "/open/crons" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "data": {
                            "total": 1,
                            "data": [
                                {
                                    "id": 3577,
                                    "name": "小米社区任务",
                                    "command": "task lcmovie_YYB-GO-Script-i_main/wx-script/xiaomi.py",
                                    "schedule": "0 8 * * *",
                                }
                            ],
                        },
                    },
                )
            if request.url.path == "/open/crons" and request.method == "PUT":
                body = json.loads(request.content.decode())
                ql_puts.append(body)
                return httpx.Response(200, json={"code": 200, "data": body})
        return httpx.Response(404, json={"error": url})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            ok_dd, msg_dd = await _sync_project_aggregated_to_ql(dd_proj_id, client=mock_client)
            assert ok_dd is True, msg_dd
            assert "呆呆面板任务" in msg_dd

            ok_ql, msg_ql = await _sync_project_aggregated_to_ql(ql_proj_id, client=mock_client)
            assert ok_ql is True, msg_ql
            assert "青龙任务" in msg_ql

    asyncio.run(_run())

    assert len(dd_puts) == 1
    assert "export YYB_SERVER=$'127.0.0.1:8000@pcmgr:111\\n127.0.0.1:8000@pcmgr:222'" in dd_puts[0]["task_before"]
    assert len(ql_puts) == 1
    assert "# taskdeck:isolated:start" in ql_puts[0]["command"]
    assert "export YYB_SERVER=$'127.0.0.1:8000@pcmgr:111\\n127.0.0.1:8000@pcmgr:222'" in ql_puts[0]["command"]
    assert "task lcmovie_YYB-GO-Script-i_main/wx-script/xiaomi.py" in ql_puts[0]["command"]
