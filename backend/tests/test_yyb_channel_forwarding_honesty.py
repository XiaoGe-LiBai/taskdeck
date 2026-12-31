"""Mock tests verifying honest YYB QR scan channel forwarding & container default fallback."""
from __future__ import annotations

import json

import httpx
import pytest

from app.core import db as core_db
from app.core.crypto import encrypt_secret
from app.core.db import utc_iso
from app.models import ServiceEndpoint
from app.services import qrcode_svc, yyb_async


def _seed_yyb_endpoint(name: str, base_url: str, default_channel: str = "pcmgr") -> int:
    with core_db.SessionLocal() as db:
        now_ts = utc_iso()
        ep = ServiceEndpoint(
            kind="yyb",
            name=name,
            base_url=base_url,
            lan_warning=True,
            enabled=True,
            status="active",
            default_scan_channel=default_channel,
            integration_token_enc=encrypt_secret("mock-bearer-token"),
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(ep)
        db.commit()
        db.refresh(ep)
        return ep.id


@pytest.mark.anyio
async def test_channel_forwarded_via_scan_settings_and_restored(client) -> None:
    ep_id = _seed_yyb_endpoint("yyb-settings-mock", "http://127.0.0.1:18801")
    yyb_async.invalidate_endpoint_cache(ep_id)

    calls: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/api/scan-settings" and request.method == "GET":
            return httpx.Response(200, json={"code": 0, "data": {"product": "appstore", "scope": "global"}})
        if request.url.path == "/api/scan-settings" and request.method == "PUT":
            return httpx.Response(200, json={"code": 0, "data": body})
        if request.url.path == "/qr" and request.method == "POST":
            return httpx.Response(200, json={"code": 0, "data": {"session_id": "up_1", "expires_in": 120}})
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        upstream, eff, mode, forwarded, msg = await qrcode_svc._create_qr_with_channel(
            ep_id,
            {},
            scan_channel="pcmgr",
            product_map={"yyb": "appstore", "pcmgr": "pcmgr", "gameassist": "gameassist"},
            http_client=mock_client,
        )

    assert upstream["session_id"] == "up_1"
    assert forwarded is True
    assert mode == "settings"
    assert eff == "pcmgr"
    assert "/api/scan-settings" in msg

    # Verify PUT switched to pcmgr, POST /qr carried product=pcmgr, and finally restored to appstore
    assert calls[0][:2] == ("GET", "/api/scan-settings")
    assert calls[1] == ("PUT", "/api/scan-settings", {"product": "pcmgr"})
    assert calls[2] == ("POST", "/qr", {"product": "pcmgr"})
    assert calls[3] == ("PUT", "/api/scan-settings", {"product": "appstore"})


@pytest.mark.anyio
async def test_channel_falls_back_honestly_to_container_default(client) -> None:
    ep_id = _seed_yyb_endpoint("yyb-container-default", "http://127.0.0.1:18802")
    yyb_async.invalidate_endpoint_cache(ep_id)

    seen_qr_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/scan-settings":
            return httpx.Response(404, json={"code": 404, "msg": "unsupported"})
        if request.url.path == "/qr" and request.method == "POST":
            seen_qr_body.update(json.loads(request.content.decode()) if request.content else {})
            # Upstream returns NO product/channel echo -> must NOT claim forwarded
            return httpx.Response(200, json={"code": 0, "data": {"session_id": "up_2", "expires_in": 120}})
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        _, eff, mode, forwarded, msg = await qrcode_svc._create_qr_with_channel(
            ep_id,
            {},
            scan_channel="gameassist",
            product_map={"yyb": "appstore", "pcmgr": "pcmgr", "gameassist": "gameassist"},
            http_client=mock_client,
        )

    assert seen_qr_body == {"product": "gameassist"}
    assert forwarded is False
    assert mode == "container_default"
    assert eff == ""
    assert "容器默认渠道" in msg


@pytest.mark.anyio
async def test_channel_confirmed_via_upstream_param_echo(client) -> None:
    ep_id = _seed_yyb_endpoint("yyb-param-echo", "http://127.0.0.1:18803")
    yyb_async.invalidate_endpoint_cache(ep_id)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/scan-settings":
            return httpx.Response(404, json={"code": 404, "msg": "unsupported"})
        if request.url.path == "/qr" and request.method == "POST":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"session_id": "up_3", "expires_in": 120, "product": "gameassist"}},
            )
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        _, eff, mode, forwarded, msg = await qrcode_svc._create_qr_with_channel(
            ep_id,
            {},
            scan_channel="gameassist",
            product_map={"yyb": "appstore", "pcmgr": "pcmgr", "gameassist": "gameassist"},
            http_client=mock_client,
        )

    assert forwarded is True
    assert mode == "param"
    assert eff == "gameassist"
    assert "透传" in msg
