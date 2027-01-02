"""Tests for admin YYB account pool: list, assign, transfer, unbind, rebind-link."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import db as core_db
from app.core.db import atomic_write_tx, utc_iso
from app.models import (
    AccountRebindLink,
    AuditLog,
    Notification,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.services import yyb_async
from app.services.yyb_async import YybError
from tests.conftest import ADMIN_EMAIL, create_invite_and_register, login_admin


def _seed_yyb_endpoint() -> int:
    now_ts = utc_iso()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        ep = ServiceEndpoint(
            name="测试应用宝节点",
            kind="yyb",
            base_url="http://127.0.0.1:18080",
            enabled=True,
            status="active",
            is_default=True,
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(ep)
        db.flush()
        return ep.id


def test_admin_yyb_pool_rbac_and_offline_degrade(client: TestClient, monkeypatch) -> None:
    _, admin_hdrs = login_admin(client)
    _, user_hdrs = create_invite_and_register(client, admin_hdrs, "pool_u1@test.local")
    ep_id = _seed_yyb_endpoint()

    # Non-admin rejected
    assert client.get("/api/admin/yyb-accounts", headers=user_hdrs).status_code == 403

    # Upstream offline degrades gracefully without 500
    async def offline_list(endpoint_id=None, *, client=None):
        raise YybError("容器离线", code="ENDPOINT_STANDBY", status_code=503)

    monkeypatch.setattr(yyb_async, "list_accounts", offline_list)
    res = client.get(f"/api/admin/yyb-accounts?endpoint_id={ep_id}", headers=admin_hdrs)
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["upstream_errors"]) == 1
    assert body["items"] == []


def test_admin_assign_transfer_unbind_and_rebind_link(client: TestClient, monkeypatch) -> None:
    _, admin_hdrs = login_admin(client)
    u1_body, _ = create_invite_and_register(client, admin_hdrs, "friend_a@test.local", nickname="朋友A")
    u2_body, _ = create_invite_and_register(client, admin_hdrs, "friend_b@test.local", nickname="朋友B")
    u1_id = u1_body["user"]["id"]
    u2_id = u2_body["user"]["id"]
    ep_id = _seed_yyb_endpoint()

    # Give u1 1 slot, u2 0 slots (to test slot guard + force_slot override)
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        u1 = db.get(User, u1_id)
        u2 = db.get(User, u2_id)
        assert u1 is not None and u2 is not None
        u1.slot_total = 1
        u2.slot_total = 0

    upstream_rows = [
        {"id": 10, "openid": "pcmgr:111111", "nickname": "春茶与暮影", "status": "alive", "scan_product": "pcmgr"},
        {"id": 11, "openid": "pcmgr:222222", "nickname": "奶茶半糖", "status": "alive", "scan_product": "pcmgr"},
    ]

    async def fake_list(endpoint_id=None, *, client=None):
        return list(upstream_rows)

    monkeypatch.setattr(yyb_async, "list_accounts", fake_list)

    # 1. Both appear as unbound
    lst = client.get("/api/admin/yyb-accounts", headers=admin_hdrs)
    assert lst.status_code == 200
    assert lst.json()["counts"]["unbound"] == 2
    assert lst.json()["counts"]["bound"] == 0

    # 2. Assign pcmgr:111111 to u2 with 0 slots -> blocked (403)
    blocked = client.post(
        "/api/admin/yyb-accounts/assign",
        headers=admin_hdrs,
        json={
            "endpoint_id": ep_id,
            "external_ref": "pcmgr:111111",
            "target_user_id": u2_id,
            "nickname": "春茶与暮影",
        },
    )
    assert blocked.status_code == 403

    # 3. Assign pcmgr:111111 to u1 (has 1 slot) -> ok
    ok_assign = client.post(
        "/api/admin/yyb-accounts/assign",
        headers=admin_hdrs,
        json={
            "endpoint_id": ep_id,
            "external_ref": "pcmgr:111111",
            "target_user_id": u1_id,
            "nickname": "春茶与暮影",
        },
    )
    assert ok_assign.status_code == 200, ok_assign.text
    acct_id = ok_assign.json()["account_id"]

    # 4. Duplicate assign returns 409
    dup = client.post(
        "/api/admin/yyb-accounts/assign",
        headers=admin_hdrs,
        json={
            "endpoint_id": ep_id,
            "external_ref": "pcmgr:111111",
            "target_user_id": u2_id,
            "force_slot": True,
        },
    )
    assert dup.status_code == 409

    # 5. Admin generates rebind link for friend's account (no plaintext stored!)
    rl = client.post(f"/api/admin/yyb-accounts/{acct_id}/rebind-link", headers=admin_hdrs)
    assert rl.status_code == 200, rl.text
    raw_tok = rl.json()["token"]
    with core_db.SessionLocal() as db:
        link_row = db.scalar(select(AccountRebindLink).where(AccountRebindLink.bound_account_id == acct_id))
        assert link_row is not None
        assert link_row.token_hash != raw_tok
        assert link_row.user_id == u1_id

    # 6. Transfer from u1 to u2 with force_slot=True -> succeeds, revokes u1's rebind link, notifies both
    tr = client.post(
        f"/api/admin/yyb-accounts/{acct_id}/transfer",
        headers=admin_hdrs,
        json={"target_user_id": u2_id, "force_slot": True},
    )
    assert tr.status_code == 200, tr.text
    with core_db.SessionLocal() as db:
        acct = db.get(UserBoundAccount, acct_id)
        assert acct is not None and acct.user_id == u2_id
        assert db.get(User, u1_id).slot_used == 0
        assert db.get(User, u2_id).slot_used == 1
        old_link = db.scalar(select(AccountRebindLink).where(AccountRebindLink.bound_account_id == acct_id))
        assert old_link is not None and old_link.revoked_at is not None
        audits = db.scalars(select(AuditLog).where(AuditLog.action == "admin.bound_account.transfer")).all()
        assert len(audits) == 1
        n_u1 = db.scalars(select(Notification).where(Notification.user_id == u1_id)).all()
        n_u2 = db.scalars(select(Notification).where(Notification.user_id == u2_id)).all()
        assert any("移出" in n.title for n in n_u1)
        assert any("转移" in n.title for n in n_u2)

    # 7. Admin unbinds acct -> releases u2's slot
    ub = client.delete(f"/api/admin/yyb-accounts/{acct_id}", headers=admin_hdrs)
    assert ub.status_code == 200, ub.text
    with core_db.SessionLocal() as db:
        assert db.get(UserBoundAccount, acct_id) is None
        assert db.get(User, u2_id).slot_used == 0

    # 8. List reflects missing state properly when local row absent upstream
    upstream_rows.clear()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        admin_u = db.scalar(select(User).where(User.email == ADMIN_EMAIL))
        assert admin_u is not None
        db.add(
            UserBoundAccount(
                user_id=admin_u.id,
                endpoint_id=ep_id,
                channel="yyb",
                external_ref="pcmgr:999999",
                nickname="消失的号",
                status="active",
                created_at=utc_iso(),
                updated_at=utc_iso(),
            )
        )
    lst2 = client.get("/api/admin/yyb-accounts?state=missing", headers=admin_hdrs)
    assert lst2.status_code == 200
    assert lst2.json()["counts"]["missing"] == 1
    assert lst2.json()["items"][0]["external_ref"] == "pcmgr:999999"
