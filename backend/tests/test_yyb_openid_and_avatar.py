"""Tests for YYB-Go OpenID ref extraction, legacy numeric ID migration, CSP avatar allowance, and metadata sync."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core import db as core_db
from app.core.security import BASELINE_SECURITY_HEADERS
from app.models import ServiceEndpoint, UserBoundAccount
from app.services import yyb_async
from tests.conftest import login_admin


def test_extract_account_ref_prefers_openid_over_numeric_id() -> None:
    payload = {
        "id": 2,
        "openid": "pcmgr:624663846",
        "nickname": "春茶与暮影",
        "avatar": "http://thirdwx.qlogo.cn/mmopen/demo/132",
        "proxy_mode": "direct",
        "next_refresh_at": 1800000000,
    }
    assert yyb_async.extract_account_ref(payload) == "pcmgr:624663846"
    meta = yyb_async.extract_account_metadata(payload)
    assert meta["id"] == 2
    assert meta["openid"] == "pcmgr:624663846"
    assert meta["avatar"] == "https://thirdwx.qlogo.cn/mmopen/demo/132"
    assert meta["proxy_mode"] == "direct"
    assert meta["next_refresh_at"] == 1800000000


def test_csp_allows_wechat_avatar_cdns() -> None:
    csp = BASELINE_SECURITY_HEADERS["Content-Security-Policy"]
    assert "https://thirdwx.qlogo.cn" in csp
    assert "https://wx.qlogo.cn" in csp


def test_legacy_numeric_ref_migrates_in_place_on_sync_and_refresh(
    client: TestClient,
    monkeypatch,
) -> None:
    admin_body, admin_hdrs = login_admin(client)
    admin_id = admin_body["user"]["id"]

    with core_db.SessionLocal() as db, core_db.atomic_write_tx(db):
        ep = ServiceEndpoint(
            kind="yyb",
            name="YYB-Go-Main",
            base_url="http://yyb-go:8000",
            enabled=True,
            status="active",
        )
        db.add(ep)
        db.flush()
        ep_id = ep.id

        # Simulate legacy QR-bound row that stored numeric id "2" instead of openid
        legacy = UserBoundAccount(
            user_id=admin_id,
            endpoint_id=ep_id,
            channel="yyb",
            external_ref="2",
            nickname="春茶与暮影",
            status="active",
            meta_json='{"id": 2}',
        )
        db.add(legacy)
        db.flush()

    async def fake_list_accounts(endpoint_id=None, *, client=None):
        return [
            {
                "id": 2,
                "openid": "pcmgr:624663846",
                "nickname": "春茶与暮影",
                "avatar": "http://thirdwx.qlogo.cn/mmopen/test/132",
                "status": "alive",
                "scan_product": "pcmgr",
                "proxy_mode": "direct",
                "next_refresh_at": 1800000000,
                "rescan_recommended": False,
                "renewal_health": "ok",
            }
        ]

    monkeypatch.setattr(yyb_async, "list_accounts", fake_list_accounts)

    sync_res = client.post("/api/me/accounts/sync-yyb", headers=admin_hdrs)
    assert sync_res.status_code == 200, sync_res.text
    s_body = sync_res.json()
    assert s_body["updated"] == 1
    assert s_body["imported"] == 0
    assert s_body["marked_offline"] == 0

    me_accs = client.get("/api/me/accounts", headers=admin_hdrs)
    assert me_accs.status_code == 200
    items = me_accs.json()["items"]
    assert len(items) == 1
    acc = items[0]
    assert acc["external_ref"] == "pcmgr:624663846"
    assert acc["yyb_id"] == 2
    assert acc["avatar"] == "https://thirdwx.qlogo.cn/mmopen/test/132"
    assert acc["proxy_mode"] == "direct"
    assert acc["next_refresh_at"] is not None
    assert acc["renewal_health"] == "ok"
