"""Tests for YYB remark sync and TaskDeck-proxied login-free QR rebind links."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.models import (
    AccountRebindLink,
    AuditLog,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.schemas.activities import YybQrStartResponse, YybQrStatusResponse
from app.services import qrcode_svc, yyb_async
from app.services.yyb_async import YybError
from tests.conftest import ADMIN_EMAIL, create_invite_and_register, login_admin


def _seed_yyb_account_for_user(
    email: str,
    *,
    external_ref: str = "pcmgr:624663846",
    nickname: str = "测试微信号",
) -> tuple[int, int, int]:
    now_ts = utc_iso()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        user = db.scalar(select(User).where(User.email == email))
        assert user is not None
        ep = db.scalar(select(ServiceEndpoint).where(ServiceEndpoint.kind == "yyb"))
        if ep is None:
            ep = ServiceEndpoint(
                name="测试YYB",
                kind="yyb",
                base_url="http://127.0.0.1:18000",
                enabled=True,
                status="active",
                is_default=True,
                created_at=now_ts,
                updated_at=now_ts,
            )
            db.add(ep)
            db.flush()
        acct = UserBoundAccount(
            user_id=user.id,
            endpoint_id=ep.id,
            channel="yyb",
            external_ref=external_ref,
            nickname=nickname,
            status="active",
            meta_json='{"login_channel": "pcmgr"}',
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(acct)
        db.flush()
        return user.id, ep.id, acct.id


def test_remark_sync_to_yyb_and_graceful_degrade(
    client: TestClient,
    monkeypatch,
) -> None:
    _, admin_headers = login_admin(client)
    _, ep_id, acct_id = _seed_yyb_account_for_user(ADMIN_EMAIL, external_ref="pcmgr:624663846")

    calls: list[tuple[int, str, str]] = []

    async def fake_set_remark(
        endpoint_id: int, ref: str, remark: str, *, client: Any = None
    ) -> dict[str, Any]:
        calls.append((endpoint_id, ref, remark))
        return {"ok": True}

    monkeypatch.setattr(yyb_async, "set_remark", fake_set_remark)

    resp = client.patch(
        f"/api/me/bound-accounts/{acct_id}/remark",
        headers=admin_headers,
        json={"remark": "主力大号"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["synced_to_upstream"] is True
    assert "同步至应用宝容器" in body["message"]
    assert body["account"]["remark"] == "主力大号"
    assert body["account"]["meta"].get("remark") == "主力大号"
    assert calls == [(ep_id, "pcmgr:624663846", "主力大号")]

    # Graceful degrade when upstream YYB is offline
    async def failing_set_remark(
        endpoint_id: int, ref: str, remark: str, *, client: Any = None
    ) -> dict[str, Any]:
        raise YybError("应用宝容器离线", code="ENDPOINT_STANDBY", status_code=503)

    monkeypatch.setattr(yyb_async, "set_remark", failing_set_remark)

    resp2 = client.patch(
        f"/api/me/bound-accounts/{acct_id}/remark",
        headers=admin_headers,
        json={"remark": "离线测试备注"},
    )
    assert resp2.status_code == 200, resp2.text
    body2 = resp2.json()
    assert body2["ok"] is True
    assert body2["synced_to_upstream"] is False
    assert "本地备注已保存" in body2["message"]
    assert body2["account"]["remark"] == "离线测试备注"


def test_rebind_link_ownership_mutex_and_no_plaintext_storage(
    client: TestClient,
) -> None:
    _, admin_headers = login_admin(client)
    _, _, acct_id = _seed_yyb_account_for_user(ADMIN_EMAIL, external_ref="pcmgr:624663846")

    # Another user cannot generate a rebind link for admin's bound account (IDOR protection)
    _, other_headers = create_invite_and_register(client, admin_headers, "other_rebind@test.local")
    forbid = client.post(
        f"/api/me/accounts/{acct_id}/rebind-link",
        headers=other_headers,
    )
    assert forbid.status_code == 404

    # Owner generates link #1
    r1 = client.post(
        f"/api/me/accounts/{acct_id}/rebind-link",
        headers=admin_headers,
    )
    assert r1.status_code == 200, r1.text
    link1 = r1.json()
    tok1 = link1["token"]
    assert link1["path"] == f"/rebind/{tok1}"
    assert link1["expires_in_seconds"] == 1800

    # Plaintext token must NEVER be stored in DB or audit logs
    with core_db.SessionLocal() as db:
        rows = db.scalars(select(AccountRebindLink)).all()
        assert len(rows) == 1
        assert rows[0].token_hash != tok1
        assert tok1 not in rows[0].token_hash
        audits = db.scalars(
            select(AuditLog).where(AuditLog.action == "bound_account.rebind_link.create")
        ).all()
        assert len(audits) == 1
        assert tok1 not in (audits[0].after_summary or "")

    # Owner generates link #2 -> link #1 must be revoked (single-active mutex)
    r2 = client.post(
        f"/api/me/accounts/{acct_id}/rebind-link",
        headers=admin_headers,
    )
    assert r2.status_code == 200, r2.text
    tok2 = r2.json()["token"]
    assert tok2 != tok1

    info1 = client.get(f"/api/public/rebind/{tok1}")
    assert info1.status_code == 200
    assert info1.json()["status"] == "revoked"

    info2 = client.get(f"/api/public/rebind/{tok2}")
    assert info2.status_code == 200
    assert info2.json()["status"] == "active"


def test_public_rebind_full_flow_and_single_use(
    client: TestClient,
    monkeypatch,
) -> None:
    _, admin_headers = login_admin(client)
    _, ep_id, acct_id = _seed_yyb_account_for_user(
        ADMIN_EMAIL,
        external_ref="pcmgr:624663846",
        nickname="春茶与暮影",
    )

    created = client.post(
        f"/api/me/accounts/{acct_id}/rebind-link",
        headers=admin_headers,
    )
    assert created.status_code == 200
    tok = created.json()["token"]

    # 1. Public info endpoint (no auth header!) returns masked ref only
    info_resp = client.get(f"/api/public/rebind/{tok}")
    assert info_resp.status_code == 200
    info = info_resp.json()
    assert info["status"] == "active"
    assert info["nickname"] == "春茶与暮影"
    assert info["masked_ref"] == "pcmgr:62***46"
    assert "624663846" not in info_resp.text

    # 2. Mock QR lifecycle
    async def fake_start_qr(
        user: User,
        *,
        endpoint_id: int | None = None,
        project_id: int | None = None,
        scan_channel: str | None = None,
        rebind_account_id: int | None = None,
        proxy: Any = None,
        http_client: Any = None,
    ) -> YybQrStartResponse:
        assert rebind_account_id == acct_id
        assert endpoint_id == ep_id
        return YybQrStartResponse(
            session_id="qr_mock_rebind_001",
            endpoint_id=ep_id,
            project_id=None,
            scan_channel=scan_channel or "pcmgr",
            effective_channel="pcmgr",
            channel_mode="param",
            channel_forwarded=True,
            channel_message="ok",
            status="waiting",
            qr_image_url="/api/activities/yyb-qr/qr_mock_rebind_001/image",
            events_url="/api/activities/yyb-qr/qr_mock_rebind_001/events",
            expires_at=utc_iso(utc_now() + timedelta(seconds=180)),
            expires_in_seconds=180,
        )

    async def fake_get_qr_image(
        session_id: str, user_id: int, *, http_client: Any = None
    ) -> tuple[bytes, str]:
        return b"\x89PNG\r\n\x1a\nFAKEPNG", "image/png"

    poll_state = {"step": 0}

    async def fake_poll_qr_status(
        session_id: str, user_id: int, *, http_client: Any = None
    ) -> YybQrStatusResponse:
        poll_state["step"] += 1
        if poll_state["step"] == 1:
            return YybQrStatusResponse(
                session_id=session_id,
                status="scanned",
                external_ref=None,
                nickname="春茶与暮影",
                bound_account_id=None,
                error_message="",
                expires_at=utc_iso(utc_now() + timedelta(seconds=120)),
            )
        return YybQrStatusResponse(
            session_id=session_id,
            status="confirmed",
            external_ref="pcmgr:624663846",
            nickname="春茶与暮影",
            bound_account_id=acct_id,
            error_message="",
            expires_at=utc_iso(utc_now() + timedelta(seconds=120)),
        )

    monkeypatch.setattr(qrcode_svc, "start_qr_session", fake_start_qr)
    monkeypatch.setattr(qrcode_svc, "get_qr_image", fake_get_qr_image)
    monkeypatch.setattr(qrcode_svc, "poll_qr_status", fake_poll_qr_status)

    # Start QR
    start_resp = client.post(
        f"/api/public/rebind/{tok}/start",
        json={"scan_channel": "pcmgr"},
    )
    assert start_resp.status_code == 200, start_resp.text
    start_data = start_resp.json()
    sid = start_data["session_id"]
    assert sid == "qr_mock_rebind_001"
    assert start_data["qr_image_url"] == f"/api/public/rebind/{tok}/qr-image/{sid}"

    # QR image works for matching session, 403 for mismatched session
    img_ok = client.get(f"/api/public/rebind/{tok}/qr-image/{sid}")
    assert img_ok.status_code == 200
    assert img_ok.content.startswith(b"\x89PNG")
    assert "no-store" in img_ok.headers.get("cache-control", "")

    img_bad = client.get(f"/api/public/rebind/{tok}/qr-image/qr_other_session")
    assert img_bad.status_code == 403

    # Poll #1 -> scanned
    s1 = client.get(f"/api/public/rebind/{tok}/status/{sid}")
    assert s1.status_code == 200
    assert s1.json()["status"] == "scanned"
    assert s1.json()["link_used"] is False

    # Poll #2 -> confirmed & marks link single-use
    s2 = client.get(f"/api/public/rebind/{tok}/status/{sid}")
    assert s2.status_code == 200
    s2_data = s2.json()
    assert s2_data["status"] == "confirmed"
    assert s2_data["link_used"] is True
    assert s2_data["masked_ref"] == "pcmgr:62***46"
    assert "624663846" not in s2.text

    # Reusing the link after confirm must be blocked with 410
    reuse = client.post(
        f"/api/public/rebind/{tok}/start",
        json={"scan_channel": "pcmgr"},
    )
    assert reuse.status_code == 410
    assert reuse.json()["code"] == "REBIND_LINK_USED"

    info_after = client.get(f"/api/public/rebind/{tok}")
    assert info_after.status_code == 200
    assert info_after.json()["status"] == "used"
